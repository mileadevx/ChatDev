import base64
import errno
import os
import stat
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from server.state import get_websocket_manager
from utils.exceptions import ValidationError
from utils.workspace_paths import session_directory_name

router = APIRouter()

MAX_FILE_SIZE = 20 * 1024 * 1024  # 20 MB
_CHUNK_SIZE = 64 * 1024


def _get_session_and_queue(session_id: str):
    manager = get_websocket_manager()
    session = manager.session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    queue = session.artifact_queue
    if queue is None:
        raise HTTPException(status_code=404, detail="Artifact stream not available")
    return manager, queue


def _session_workspace_root(manager, session_id: str) -> Path:
    """Resolve the workspace directory owned by ``session_id``."""
    try:
        return (
            manager.attachment_service.attachments_root
            / session_directory_name(session_id)
        ).resolve()
    except (OSError, RuntimeError, ValueError, ValidationError) as exc:
        raise HTTPException(
            status_code=404, detail="Artifact content unavailable"
        ) from exc


def _verify_open_target(
    fd: int, root: Path, resolved: Path, opened: os.stat_result
) -> None:
    """Prove that ``fd`` still points at a file inside ``root``."""
    try:
        raw_target = os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        # No procfs: compare the descriptor against an lstat of the path.
        try:
            linked = os.lstat(resolved)
        except OSError as exc:
            raise HTTPException(
                status_code=404, detail="Artifact content unavailable"
            ) from exc
        if stat.S_ISLNK(linked.st_mode) or (
            linked.st_dev,
            linked.st_ino,
        ) != (opened.st_dev, opened.st_ino):
            raise HTTPException(status_code=404, detail="Artifact content unavailable")
        return

    if raw_target.endswith(" (deleted)"):
        raise HTTPException(status_code=404, detail="Artifact content unavailable")
    try:
        target = Path(raw_target).resolve()
        linked = os.stat(target)
    except (OSError, RuntimeError) as exc:
        raise HTTPException(
            status_code=404, detail="Artifact content unavailable"
        ) from exc
    if not target.is_relative_to(root) or (
        linked.st_dev,
        linked.st_ino,
    ) != (opened.st_dev, opened.st_ino):
        raise HTTPException(status_code=404, detail="Artifact content unavailable")


def _open_confined_file(
    root: Path, local_path: Optional[str]
) -> Optional[tuple[int, os.stat_result]]:
    """Open ``local_path`` and prove the descriptor stays inside ``root``.

    Missing files yield ``None``; paths escaping the session workspace,
    symlinks, hardlinks and non-regular files raise 404.
    """
    if not local_path:
        return None
    try:
        resolved = Path(local_path).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if not resolved.is_relative_to(root):
        raise HTTPException(status_code=404, detail="Artifact content unavailable")

    no_follow = getattr(os, "O_NOFOLLOW", None)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    fd: Optional[int] = None
    try:
        if no_follow is not None:
            try:
                fd = os.open(resolved, flags | no_follow)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise HTTPException(
                        status_code=404, detail="Artifact content unavailable"
                    ) from exc
                if exc.errno == errno.ENOENT:
                    return None
                if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                    raise HTTPException(
                        status_code=404, detail="Artifact content unavailable"
                    ) from exc
        if fd is None:
            # Platform rejected O_NOFOLLOW: refuse symlinks explicitly.
            linked = os.lstat(resolved)
            if stat.S_ISLNK(linked.st_mode):
                raise HTTPException(
                    status_code=404, detail="Artifact content unavailable"
                )
            fd = os.open(resolved, flags)
    except FileNotFoundError:
        return None
    except HTTPException:
        raise
    except OSError as exc:
        raise HTTPException(
            status_code=404, detail="Artifact content unavailable"
        ) from exc

    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink > 1:
            raise HTTPException(status_code=404, detail="Artifact content unavailable")
        _verify_open_target(fd, root, resolved, opened)
    except BaseException:
        os.close(fd)
        raise
    return fd, opened


def _encode_fd_to_data_uri(fd: int, mime_type: str) -> str:
    with os.fdopen(os.dup(fd), "rb") as handle:
        data = handle.read()
    return f"data:{mime_type};base64,{base64.b64encode(data).decode('utf-8')}"


def _content_disposition(name: Optional[str], disposition: str) -> Optional[str]:
    if not name:
        return None
    encoded = quote(name)
    if encoded != name:
        return f"{disposition}; filename*=utf-8''{encoded}"
    return f'{disposition}; filename="{name}"'


class _FDStream:
    """Iterate an open descriptor and close it exactly once.

    Starlette runs the response background callback on the normal path, and
    ``__del__`` covers aborted or cancelled responses where that callback is
    skipped, so the descriptor cannot outlive the response. ``close()`` is
    idempotent so teardown order does not matter.
    """

    def __init__(self, fd: int) -> None:
        self._fd = fd
        self._closed = False

    def __iter__(self) -> "_FDStream":
        return self

    def __next__(self) -> bytes:
        if self._closed:
            raise StopIteration
        chunk = os.read(self._fd, _CHUNK_SIZE)
        if not chunk:
            self.close()
            raise StopIteration
        return chunk

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            os.close(self._fd)

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


@router.get("/api/sessions/{session_id}/artifacts/{artifact_id}")
async def get_artifact(
    session_id: str,
    artifact_id: str,
    mode: str = Query("meta", pattern="^(meta|stream)$"),
    download: bool = Query(False),
):
    manager, _ = _get_session_and_queue(session_id)
    store = manager.attachment_service.get_attachment_store(session_id)
    record = store.get(artifact_id)
    if not record:
        raise HTTPException(status_code=404, detail="Artifact not found")

    ref = record.ref
    root = _session_workspace_root(manager, session_id)

    if mode == "stream":
        opened = _open_confined_file(root, ref.local_path)
        if opened is None:
            detail = (
                "Artifact content unavailable"
                if not ref.local_path
                else "Artifact file missing"
            )
            raise HTTPException(status_code=404, detail=detail)
        fd, stat_result = opened
        media_type = ref.mime_type or "application/octet-stream"
        headers = {"content-length": str(stat_result.st_size)}
        disposition = _content_disposition(
            ref.name, "attachment" if download else "inline"
        )
        if disposition:
            headers["content-disposition"] = disposition
        body = _FDStream(fd)
        return StreamingResponse(
            body,
            media_type=media_type,
            headers=headers,
            background=BackgroundTask(body.close),
        )

    data_uri = ref.data_uri
    if not data_uri:
        opened = _open_confined_file(root, ref.local_path)
        if opened is None and ref.local_path:
            raise HTTPException(status_code=404, detail="Artifact file missing")
        if opened is not None:
            fd, stat_result = opened
            try:
                if stat_result.st_size <= MAX_FILE_SIZE:
                    data_uri = _encode_fd_to_data_uri(
                        fd, ref.mime_type or "application/octet-stream"
                    )
            finally:
                os.close(fd)
    return {
        "artifact_id": artifact_id,
        "name": ref.name,
        "mime_type": ref.mime_type,
        "size": ref.size,
        "sha256": ref.sha256,
        "data_uri": data_uri,
        "extra": record.extra,
    }
