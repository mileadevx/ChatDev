import asyncio
import errno
import os
import re
import shutil
import stat
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from server.settings import WARE_HOUSE_DIR
from utils.exceptions import ResourceNotFoundError, SecurityError, ValidationError
from utils.structured_logger import get_server_logger, LogType
from utils.workspace_paths import resolve_workspace_path, session_directory_name

router = APIRouter()

_COPY_CHUNK_SIZE = 1024 * 1024


def _zip_info(
    arcname: str, stat_result: os.stat_result, *, is_dir: bool = False
) -> zipfile.ZipInfo:
    # ZIP stores DOS timestamps: 1980-01-01 .. 2107-12-31. Clamp in UTC so a
    # server time zone west or east of UTC cannot push the year out of range.
    stamp = min(max(int(stat_result.st_mtime), 315532800), 4354819198)
    info = zipfile.ZipInfo(
        arcname + ("/" if is_dir else ""),
        date_time=time.gmtime(stamp)[:6],
    )
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (stat_result.st_mode & 0xFFFF) << 16
    if is_dir:
        info.external_attr |= 0x10
    return info


def _open_archive_entry(
    path: Path, root: Path
) -> Optional[tuple[int, os.stat_result]]:
    """Open one session file without following links or leaving ``root``.

    Symlinks, hardlinks and non-regular files yield ``None``.
    """
    no_follow = getattr(os, "O_NOFOLLOW", None)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    fd: Optional[int] = None
    try:
        if no_follow is not None:
            try:
                fd = os.open(path, flags | no_follow)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    return None
                if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                    raise
        if fd is None:
            if stat.S_ISLNK(os.lstat(path).st_mode):
                return None
            fd = os.open(path, flags)
    except FileNotFoundError:
        return None

    opened_ok = False
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink > 1:
            return None
        try:
            raw_target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            raw_target = None
        if raw_target is None:
            linked = os.lstat(path)
            if stat.S_ISLNK(linked.st_mode) or (
                linked.st_dev,
                linked.st_ino,
            ) != (opened.st_dev, opened.st_ino):
                return None
        else:
            if raw_target.endswith(" (deleted)"):
                return None
            target = Path(raw_target).resolve()
            linked = os.stat(target)
            if not target.is_relative_to(root):
                raise SecurityError(
                    "Session downloads must not follow symbolic links"
                )
            if (linked.st_dev, linked.st_ino) != (opened.st_dev, opened.st_ino):
                return None
        opened_ok = True
        return fd, opened
    except OSError:
        return None
    finally:
        if not opened_ok:
            os.close(fd)


def _build_zip(session_path: Path, dir_name: str, zip_path: Path) -> None:
    """Collect session files and write them into ``zip_path``.

    Symlinks and hardlinks are skipped and any path resolving outside the
    session directory aborts the archive. Files are streamed from a descriptor
    opened with ``O_NOFOLLOW`` so a link flip cannot swap in foreign content.
    This runs in a worker thread so a large session does not block the event
    loop.
    """
    root = session_path.resolve()
    entries = [session_path]
    for path in session_path.rglob("*"):
        if path.is_symlink():
            continue
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            continue
        if not resolved.is_relative_to(root):
            raise SecurityError("Session downloads must not follow symbolic links")
        try:
            mode = path.lstat().st_mode
        except OSError:
            continue
        if stat.S_ISREG(mode) or stat.S_ISDIR(mode):
            entries.append(path)

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in entries:
            try:
                entry_stat = path.lstat()
            except OSError:
                continue
            arcname = str(Path(dir_name) / path.relative_to(session_path))
            if stat.S_ISDIR(entry_stat.st_mode):
                archive.writestr(_zip_info(arcname, entry_stat, is_dir=True), b"")
                continue
            if not stat.S_ISREG(entry_stat.st_mode) or entry_stat.st_nlink > 1:
                continue
            opened = _open_archive_entry(path, root)
            if opened is None:
                continue
            fd, opened_stat = opened
            try:
                info = _zip_info(arcname, opened_stat)
                with archive.open(info, "w") as destination, os.fdopen(
                    os.dup(fd), "rb"
                ) as source:
                    shutil.copyfileobj(source, destination, length=_COPY_CHUNK_SIZE)
            finally:
                os.close(fd)


@router.get("/api/sessions/{session_id}/download")
async def download_session(session_id: str):
    try:
        if not re.match(r"^[a-zA-Z0-9_-]+$", session_id):
            logger = get_server_logger()
            logger.log_security_event(
                "INVALID_SESSION_ID_FORMAT",
                f"Invalid session_id format: {session_id}",
                details={"received_session_id": session_id},
            )
            raise ValidationError(
                "Invalid session_id: only letters, digits, underscores, and hyphens are allowed",
                field="session_id",
            )

        dir_name = session_directory_name(session_id)
        session_path = resolve_workspace_path(WARE_HOUSE_DIR, dir_name)

        if not session_path.exists() or not session_path.is_dir():
            raise ResourceNotFoundError(
                "Session directory not found",
                resource_type="session",
                resource_id=session_id,
            )

        if (WARE_HOUSE_DIR / dir_name).is_symlink():
            raise SecurityError("Session downloads must not follow symbolic links")

        with tempfile.NamedTemporaryFile(delete=False, suffix=".zip") as tmp_file:
            zip_path = Path(tmp_file.name)

        keep_zip = False
        try:
            await asyncio.to_thread(_build_zip, session_path, dir_name, zip_path)
            keep_zip = True
        except SecurityError:
            raise
        except Exception as exc:
            logger = get_server_logger()
            logger.log_exception(exc, f"Failed to create zip archive for session: {session_id}")
            raise HTTPException(status_code=500, detail="Failed to create zip archive")
        finally:
            # A cancelled request never reaches FileResponse, so drop the
            # partial archive here instead of leaking it in /tmp.
            if not keep_zip and zip_path.exists():
                zip_path.unlink()

        logger = get_server_logger()
        logger.info(
            "Session download prepared",
            log_type=LogType.WORKFLOW,
            session_id=session_id,
            archive_path=str(zip_path),
        )

        def cleanup_zip():
            if zip_path.exists():
                zip_path.unlink()

        return FileResponse(
            path=zip_path,
            filename=f"{dir_name}.zip",
            media_type="application/zip",
            background=BackgroundTask(cleanup_zip),
        )
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except SecurityError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ResourceNotFoundError:
        raise HTTPException(status_code=404, detail="Session directory not found")
    except HTTPException:
        raise
    except Exception as exc:
        logger = get_server_logger()
        logger.log_exception(exc, f"Unexpected error during session download: {session_id}")
        raise HTTPException(status_code=500, detail="Failed to download session")
