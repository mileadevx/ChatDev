"""Regression coverage for the audit fixes.

Each test asserts the fixed behaviour rather than the pre-fix behaviour:

* removed ``/api/tools/local`` and ``/api/workflows/<name>/args`` endpoints
* RFC 5987 file names for artifact downloads
* artifact metadata no longer exposes ``local_path``
* upload and batch resource caps
* per-session batch concurrency guard
* concurrent workflow execution guard
* YAML path confinement
* ``.yml`` workflow listing
* wildcard CORS removal
* function catalog refresh
* safe YAML loading
* silent ``check.load_config``
* the off-loop session zip helper
"""

import asyncio
import io
import json
import os
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

import runtime.sdk  # noqa: F401  # initialise runtime before check.check to avoid its circular import
from check.check import load_config
from entity.configs import DesignConfig
from entity.messages import (
    AttachmentRef,
    Message,
    MessageBlock,
    MessageBlockType,
    MessageRole,
)
from server.bootstrap import init_app
from server import settings as server_settings
from server import state
from server.routes import ALL_ROUTERS, execute_sync, sessions, workflows
from server.routes.artifacts import _FDStream
from server.services import batch_run_service as batch_run_service_module
from server.services import workflow_run_service as workflow_run_service_module
from server.services.batch_parser import BatchTask
from server.services.batch_run_service import BatchRunService
from server.services.session_store import SessionStatus
from server.services.websocket_manager import WebSocketManager
from server.services.workflow_run_service import WorkflowRunService
from server.services.workflow_storage import resolve_workflow_path
from utils import function_catalog as function_catalog_module
from utils import middleware as middleware_module
from utils.attachments import AttachmentRecord
from utils.error_handler import add_exception_handlers
from utils.exceptions import SecurityError, ValidationError
from utils.function_catalog import FunctionCatalog
from utils.io_utils import read_yaml
from utils.workspace_paths import session_directory_name


REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO = REPO_ROOT / "yaml_instance/demo_loop_counter.yaml"
CSV = b"task\nhello\n"
ARTIFACT_BYTES = b"artifact payload"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    manager = WebSocketManager()
    monkeypatch.setattr(manager, "_start_gc", lambda: None)
    monkeypatch.setattr(state, "websocket_manager", manager)
    app = FastAPI()
    add_exception_handlers(app)
    for router in ALL_ROUTERS:
        app.include_router(router)
    with TestClient(app) as client:
        yield client, manager


def create_artifact(
    manager,
    tmp_path,
    *,
    session_id="artifact_session",
    name="图片.png",
    data=ARTIFACT_BYTES,
    mime_type="image/png",
):
    manager.session_store.create_session(
        yaml_file="demo_loop_counter.yaml",
        task_prompt="test",
        session_id=session_id,
    )
    store = manager.attachment_service.get_attachment_store(session_id)
    source = tmp_path / f"artifact-source-{session_id}{Path(name).suffix}"
    source.write_bytes(data)
    return store.register_file(source, display_name=name, mime_type=mime_type)


def write_raw_manifest_record(
    manager,
    session_id,
    local_path,
    *,
    attachment_id="raw-artifact",
    name="raw.bin",
    mime_type="application/octet-stream",
    size=None,
):
    """Persist an artifact record whose local_path bypasses register_file."""

    store = manager.attachment_service.get_attachment_store(session_id)
    record = AttachmentRecord(
        ref=AttachmentRef(
            attachment_id=attachment_id,
            name=name,
            mime_type=mime_type,
            local_path=str(local_path),
            size=size,
        )
    )
    manifest = store.export_manifest()
    manifest[attachment_id] = record.to_dict()
    store.manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return record


def wait_until(predicate, timeout=3.0, interval=0.01):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def test_removed_endpoints_are_gone(api):
    client, _ = api
    paths = {getattr(route, "path", "") for router in ALL_ROUTERS for route in router.routes}
    assert "/api/tools/local" not in paths
    assert not any(path.endswith("/args") for path in paths)

    assert client.get("/api/tools/local").status_code == 404
    assert client.post("/api/tools/local").status_code == 404
    assert client.get("/api/workflows/demo_loop_counter.yaml/args").status_code == 404


def test_non_latin1_artifact_download_uses_rfc5987_filename(api, tmp_path):
    client, manager = api
    record = create_artifact(manager, tmp_path)

    response = client.get(
        f"/api/sessions/artifact_session/artifacts/{record.ref.attachment_id}",
        params={"mode": "stream", "download": "true"},
    )

    assert response.status_code == 200, response.text
    assert response.content == ARTIFACT_BYTES
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert "filename*=utf-8''" in disposition
    assert "%E5%9B%BE%E7%89%87.png" in disposition


def test_artifact_metadata_does_not_expose_local_path(api, tmp_path):
    client, manager = api
    record = create_artifact(manager, tmp_path)

    response = client.get(
        f"/api/sessions/artifact_session/artifacts/{record.ref.attachment_id}",
        params={"mode": "meta"},
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["artifact_id"] == record.ref.attachment_id
    assert payload["name"] == "图片.png"
    assert "local_path" not in payload


def test_attachment_manifest_does_not_expose_local_path(api, tmp_path):
    client, manager = api
    record = create_artifact(manager, tmp_path)

    response = client.get("/api/uploads/artifact_session")

    assert response.status_code == 200, response.text
    entry = response.json()["attachments"][record.ref.attachment_id]
    assert entry["ref"]["name"] == "图片.png"
    assert "local_path" not in entry["ref"]


def test_upload_size_cap(api, monkeypatch):
    client, manager = api
    manager.session_store.create_session(
        yaml_file="demo_loop_counter.yaml", task_prompt="test", session_id="upload_cap"
    )
    monkeypatch.setattr(server_settings, "MAX_UPLOAD_BYTES", 16)

    too_big = client.post("/api/uploads/upload_cap", files={"file": ("big.bin", b"x" * 17)})
    assert too_big.status_code == 413, too_big.text
    assert client.get("/api/uploads/upload_cap").json()["attachments"] == {}

    accepted = client.post("/api/uploads/upload_cap", files={"file": ("small.bin", b"x" * 8)})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["size"] == 8


def test_batch_file_size_and_parallel_caps(api, monkeypatch):
    client, _ = api
    with client.websocket_connect("/ws?session_id=batch_limits") as ws:
        ws.receive_json()
        payload = {
            "session_id": "batch_limits",
            "yaml_file": "demo_loop_counter.yaml",
            "max_parallel": "1",
        }

        monkeypatch.setattr(server_settings, "MAX_BATCH_BYTES", 8)
        too_big = client.post(
            "/api/workflows/batch", data=payload, files={"file": ("batch.csv", CSV)}
        )
        assert too_big.status_code == 413, too_big.text

        monkeypatch.setattr(server_settings, "MAX_BATCH_BYTES", 1024)
        monkeypatch.setattr(server_settings, "MAX_BATCH_PARALLEL", 2)
        too_parallel = client.post(
            "/api/workflows/batch",
            data={**payload, "max_parallel": "3"},
            files={"file": ("batch.csv", CSV)},
        )
        assert too_parallel.status_code == 400, too_parallel.text
        assert "max_parallel" in too_parallel.json()["detail"]

    assert "batch_limits" not in BatchRunService._active_sessions


def test_batch_guard_acquire_release_unit():
    session_id = "batch_guard_unit"
    try:
        assert BatchRunService.try_acquire(session_id) is True
        assert BatchRunService.try_acquire(session_id) is False
    finally:
        BatchRunService.release(session_id)
    assert BatchRunService.try_acquire(session_id) is True
    BatchRunService.release(session_id)


def test_run_batch_releases_acquired_session(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    session_id = "batch_release"
    assert BatchRunService.try_acquire(session_id)

    messages = []

    async def send_message(sid, message):
        messages.append((sid, message))

    manager = Mock()
    manager.send_message = send_message

    asyncio.run(BatchRunService().run_batch(session_id, "demo.yaml", [], manager))

    assert session_id not in BatchRunService._active_sessions
    assert messages and messages[-1][1]["type"] == "batch_completed"


def test_batch_route_rejects_second_concurrent_run(api, monkeypatch):
    client, _ = api
    session_id = "batch_concurrent"
    gate = threading.Event()

    async def slow_run_batch(self, sid, *args, **kwargs):
        try:
            await asyncio.to_thread(gate.wait, 5)
        finally:
            BatchRunService.release(sid)

    monkeypatch.setattr(BatchRunService, "run_batch", slow_run_batch)
    payload = {
        "session_id": session_id,
        "yaml_file": "demo_loop_counter.yaml",
        "max_parallel": "1",
    }

    try:
        with client.websocket_connect(f"/ws?session_id={session_id}") as ws:
            ws.receive_json()
            first = client.post(
                "/api/workflows/batch", data=payload, files={"file": ("batch.csv", CSV)}
            )
            assert first.status_code == 200, first.text

            second = client.post(
                "/api/workflows/batch", data=payload, files={"file": ("batch.csv", CSV)}
            )
            assert second.status_code == 409, second.text
            assert "already running" in second.json()["detail"]

            gate.set()
            deadline = time.time() + 5
            while session_id in BatchRunService._active_sessions and time.time() < deadline:
                time.sleep(0.01)
            assert session_id not in BatchRunService._active_sessions
    finally:
        gate.set()
        BatchRunService.release(session_id)


def test_execute_rejects_running_session(api, monkeypatch):
    client, manager = api
    manager.session_store.create_session(
        yaml_file="demo_loop_counter.yaml", task_prompt="test", session_id="busy_session"
    )
    manager.session_store.update_session_status("busy_session", SessionStatus.RUNNING)
    started = Mock(side_effect=AssertionError("start_workflow must not be scheduled"))
    monkeypatch.setattr(manager.workflow_run_service, "start_workflow", started)

    with client.websocket_connect("/ws?session_id=busy_session") as ws:
        ws.receive_json()
        response = client.post(
            "/api/workflow/execute",
            json={
                "yaml_file": "demo_loop_counter.yaml",
                "task_prompt": "test",
                "session_id": "busy_session",
            },
        )

    assert response.status_code == 409, response.text
    assert "already running" in response.json()["detail"]
    started.assert_not_called()


def test_yaml_path_confinement(api, monkeypatch, tmp_path):
    client, _ = api

    with pytest.raises(SecurityError):
        execute_sync._resolve_yaml_path("/etc/passwd")
    with pytest.raises(SecurityError):
        execute_sync._resolve_yaml_path("../../etc/passwd")

    assert execute_sync._resolve_yaml_path(DEMO) == DEMO.resolve()

    monkeypatch.chdir(REPO_ROOT)
    assert execute_sync._resolve_yaml_path("demo_loop_counter.yaml") == DEMO.resolve()

    confined = tmp_path / "confined_yaml"
    confined.mkdir()
    (confined / "local.yaml").write_text("version: 0.4.0\n", encoding="utf-8")
    monkeypatch.setattr(execute_sync, "YAML_DIR", confined)
    assert execute_sync._resolve_yaml_path("local.yaml") == (confined / "local.yaml").resolve()
    with pytest.raises(SecurityError):
        execute_sync._resolve_yaml_path("../local.yaml")

    response = client.post(
        "/api/workflow/run", json={"yaml_file": "/etc/passwd", "task_prompt": "test"}
    )
    assert response.status_code == 403, response.text


def test_workflow_listing_includes_yml(api, monkeypatch, tmp_path):
    client, _ = api
    flows = tmp_path / "listed_workflows"
    flows.mkdir()
    (flows / "a.yaml").write_text("version: 0.4.0\n", encoding="utf-8")
    (flows / "b.yml").write_text("version: 0.4.0\n", encoding="utf-8")
    (flows / "ignored.txt").write_text("not a workflow\n", encoding="utf-8")
    monkeypatch.setattr(workflows, "YAML_DIR", flows)

    response = client.get("/api/workflows")

    assert response.status_code == 200, response.text
    assert response.json()["workflows"] == ["a.yaml", "b.yml"]


def test_cors_does_not_allow_arbitrary_origins(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CORS_ALLOW_ORIGINS", raising=False)
    manager = WebSocketManager()
    monkeypatch.setattr(manager, "_start_gc", lambda: None)
    monkeypatch.setattr(state, "websocket_manager", manager)
    flows = tmp_path / "cors_workflows"
    flows.mkdir()
    (flows / "a.yaml").write_text("version: 0.4.0\n", encoding="utf-8")
    monkeypatch.setattr(workflows, "YAML_DIR", flows)

    app = FastAPI()
    init_app(app)
    with TestClient(app) as client:
        evil = client.get("/api/workflows", headers={"Origin": "https://evil.example"})
        assert evil.status_code == 200
        allow_origin = evil.headers.get("access-control-allow-origin")
        assert allow_origin not in {"*", "https://evil.example"}

        allowed = client.get("/api/workflows", headers={"Origin": "http://localhost:5173"})
        assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_function_catalog_refresh_picks_up_and_drops_functions(tmp_path):
    catalog_dir = tmp_path / "catalog"
    catalog_dir.mkdir()
    module = catalog_dir / "public_tools.py"

    catalog = FunctionCatalog(catalog_dir)
    catalog.refresh()
    assert catalog.load_error is None
    assert catalog.list_function_names() == []

    module.write_text("def public_ping() -> str:\n    return 'pong'\n", encoding="utf-8")
    catalog.refresh()
    assert catalog.load_error is None
    assert "public_ping" in catalog.list_function_names()

    module.unlink()
    catalog.refresh()
    assert catalog.load_error is None
    assert "public_ping" not in catalog.list_function_names()


def test_read_yaml_rejects_python_object_tags(tmp_path):
    marker = tmp_path / "pwned"
    payload = f"!!python/object/apply:os.system ['touch {marker}']\n"
    config = tmp_path / "evil.yaml"
    config.write_text(payload, encoding="utf-8")

    with pytest.raises(yaml.YAMLError):
        read_yaml(config)
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(payload)
    assert not marker.exists()

    normal = tmp_path / "normal.yaml"
    normal.write_text("name: demo\nitems: [1, 2]\n", encoding="utf-8")
    assert read_yaml(normal) == {"name": "demo", "items": [1, 2]}
    assert read_yaml(normal) == yaml.safe_load(normal.read_text(encoding="utf-8"))

    # ``!!python/tuple`` distinguishes FullLoader from SafeLoader: the former
    # constructs a tuple, so read_yaml must reject it after the loader swap.
    tuple_tag = tmp_path / "tuple.yaml"
    tuple_tag.write_text("value: !!python/tuple [1, 2]\n", encoding="utf-8")
    assert yaml.full_load(tuple_tag.read_text(encoding="utf-8")) == {"value": (1, 2)}
    with pytest.raises(yaml.YAMLError):
        read_yaml(tuple_tag)


def test_load_config_does_not_print_workflow_ok(capsys):
    design = load_config(DEMO)

    assert isinstance(design, DesignConfig)
    captured = capsys.readouterr()
    assert "Workflow OK." not in captured.out


def test_build_zip_skips_symlinks_and_archives_files(tmp_path):
    session_dir = tmp_path / "WareHouse/session_zip"
    (session_dir / "nested").mkdir(parents=True)
    (session_dir / "run.log").write_bytes(b"workflow log")
    (session_dir / "nested/result.txt").write_bytes(b"nested result")
    outside = tmp_path / "secret.txt"
    outside.write_text("outside secret", encoding="utf-8")
    (session_dir / "link.txt").symlink_to(outside)

    archive_path = tmp_path / "session.zip"
    sessions._build_zip(session_dir, "session_zip", archive_path)

    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        assert "session_zip/run.log" in names
        assert "session_zip/nested/result.txt" in names
        assert "session_zip/link.txt" not in names
        assert archive.read("session_zip/run.log") == b"workflow log"
        assert archive.read("session_zip/nested/result.txt") == b"nested result"


# ---------------------------------------------------------------------------
# Artifact path isolation
# ---------------------------------------------------------------------------


def test_artifact_rejects_cross_session_record(api, tmp_path):
    client, manager = api
    for session_id in ("artifact_cross_a", "artifact_cross_b"):
        manager.session_store.create_session(
            yaml_file="demo_loop_counter.yaml",
            task_prompt="test",
            session_id=session_id,
        )

    foreign_store = manager.attachment_service.get_attachment_store("artifact_cross_b")
    foreign_source = tmp_path / "foreign-secret.txt"
    foreign_source.write_text("session B secret", encoding="utf-8")
    foreign_record = foreign_store.register_file(foreign_source, display_name="foreign.txt")

    own_store = manager.attachment_service.get_attachment_store("artifact_cross_a")
    record = own_store.register_file(
        Path(foreign_record.ref.local_path),
        display_name="stolen.txt",
        mime_type="text/plain",
        copy_file=False,
    )

    for mode in ("stream", "meta"):
        response = client.get(
            f"/api/sessions/artifact_cross_a/artifacts/{record.ref.attachment_id}",
            params={"mode": mode},
        )
        assert response.status_code == 404, response.text
        assert b"session B secret" not in response.content
        assert "local_path" not in response.text


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo"])
@pytest.mark.parametrize("mode", ["stream", "meta"])
def test_artifact_rejects_links_and_special_files(api, tmp_path, kind, mode):
    client, manager = api
    session_id = f"artifact_{kind}_{mode}"
    manager.session_store.create_session(
        yaml_file="demo_loop_counter.yaml",
        task_prompt="test",
        session_id=session_id,
    )
    workspace = manager.attachment_service.attachments_root / session_directory_name(session_id)
    workspace.mkdir(parents=True, exist_ok=True)
    target = "/etc/passwd"
    secret = b"root:"

    if kind == "symlink":
        artifact_path = workspace / "linked.txt"
        artifact_path.symlink_to(target)
    elif kind == "hardlink":
        source_session = f"{session_id}_source"
        manager.session_store.create_session(
            yaml_file="demo_loop_counter.yaml",
            task_prompt="test",
            session_id=source_session,
        )
        source_store = manager.attachment_service.get_attachment_store(source_session)
        other = tmp_path / f"other-{mode}.txt"
        other.write_bytes(b"other session content")
        other_record = source_store.register_file(other, display_name="other.txt")
        secret = b"other session content"
        artifact_path = workspace / "hardlinked.txt"
        os.link(Path(other_record.ref.local_path), artifact_path)
    else:
        if not hasattr(os, "mkfifo"):
            pytest.skip("os.mkfifo is unavailable on this platform")
        artifact_path = workspace / "pipe.bin"
        os.mkfifo(artifact_path)

    record = write_raw_manifest_record(manager, session_id, artifact_path, name="leak.bin")

    started = time.monotonic()
    response = client.get(
        f"/api/sessions/{session_id}/artifacts/{record.ref.attachment_id}",
        params={"mode": mode},
    )
    elapsed = time.monotonic() - started

    assert response.status_code == 404, response.text
    assert elapsed < 2.0
    assert secret not in response.content
    assert "local_path" not in response.text


def test_normal_artifact_stream_and_meta_are_well_formed(api, tmp_path):
    client, manager = api
    record = create_artifact(
        manager,
        tmp_path,
        session_id="artifact_normal",
        name="report.txt",
        data=b"plain report",
        mime_type="text/plain",
    )
    base_url = f"/api/sessions/artifact_normal/artifacts/{record.ref.attachment_id}"

    streamed = client.get(base_url, params={"mode": "stream"})
    assert streamed.status_code == 200, streamed.text
    assert streamed.content == b"plain report"
    assert int(streamed.headers["content-length"]) == len(b"plain report")
    assert streamed.headers["content-type"].startswith("text/plain")
    assert streamed.headers["content-disposition"] == 'inline; filename="report.txt"'

    attachment = client.get(base_url, params={"mode": "stream", "download": "true"})
    assert attachment.status_code == 200
    assert attachment.headers["content-disposition"] == 'attachment; filename="report.txt"'

    meta = client.get(base_url, params={"mode": "meta"})
    assert meta.status_code == 200, meta.text
    payload = meta.json()
    assert payload["artifact_id"] == record.ref.attachment_id
    assert payload["size"] == len(b"plain report")
    assert "local_path" not in payload


def test_non_ascii_artifact_stream_uses_rfc5987_attachment_filename(api, tmp_path):
    client, manager = api
    record = create_artifact(manager, tmp_path, session_id="artifact_unicode")

    response = client.get(
        f"/api/sessions/artifact_unicode/artifacts/{record.ref.attachment_id}",
        params={"mode": "stream", "download": "true"},
    )

    assert response.status_code == 200, response.text
    assert response.content == ARTIFACT_BYTES
    assert int(response.headers["content-length"]) == len(ARTIFACT_BYTES)
    disposition = response.headers["content-disposition"]
    assert "filename*=utf-8''%E5%9B%BE%E7%89%87.png" in disposition
    assert "filename=\"图片.png\"" not in disposition


def test_http_artifact_stream_delivers_multi_chunk_bytes(api, tmp_path):
    client, manager = api
    payload = bytes(range(256)) * 800  # larger than several 64 KiB read chunks
    record = create_artifact(
        manager,
        tmp_path,
        session_id="artifact_stream_bytes",
        name="large.bin",
        data=payload,
        mime_type="application/octet-stream",
    )

    response = client.get(
        f"/api/sessions/artifact_stream_bytes/artifacts/{record.ref.attachment_id}",
        params={"mode": "stream"},
    )

    assert response.status_code == 200, response.text
    assert response.content == payload
    assert int(response.headers["content-length"]) == len(payload)


def test_fd_stream_finalizer_closes_descriptor(tmp_path):
    import gc

    path = tmp_path / "stream-del.bin"
    path.write_bytes(b"stream bytes")
    fd = os.open(path, os.O_RDONLY)
    stream = _FDStream(fd)

    del stream
    gc.collect()

    with pytest.raises(OSError):
        os.fstat(fd)


def test_artifact_meta_and_stream_report_missing_file_as_404(api, tmp_path):
    client, manager = api
    session_id = "artifact_missing"
    create_artifact(
        manager,
        tmp_path,
        session_id=session_id,
        name="gone.txt",
        data=b"gone",
        mime_type="text/plain",
    )
    store = manager.attachment_service.get_attachment_store(session_id)
    record = next(iter(store.list_records().values()))
    Path(record.ref.local_path).unlink()

    base_url = f"/api/sessions/{session_id}/artifacts/{record.ref.attachment_id}"
    meta = client.get(base_url, params={"mode": "meta"})
    assert meta.status_code == 404, meta.text
    streamed = client.get(base_url, params={"mode": "stream"})
    assert streamed.status_code == 404, streamed.text


def test_fd_stream_close_is_idempotent_and_stops_iteration(tmp_path):
    path = tmp_path / "stream.bin"
    path.write_bytes(b"stream bytes")
    fd = os.open(path, os.O_RDONLY)
    stream = _FDStream(fd)

    assert next(stream) == b"stream bytes"
    with pytest.raises(StopIteration):
        next(stream)
    stream.close()
    stream.close()
    with pytest.raises(OSError):
        os.fstat(fd)

    fd = os.open(path, os.O_RDONLY)
    stream = _FDStream(fd)
    stream.close()
    stream.close()
    with pytest.raises(StopIteration):
        next(stream)


def test_download_zip_skips_foreign_links_and_empty_session_is_valid(api, tmp_path, monkeypatch):
    client, _ = api
    monkeypatch.setattr(sessions, "WARE_HOUSE_DIR", tmp_path / "WareHouse")

    session_dir = tmp_path / "WareHouse/session_zipdeep"
    (session_dir / "nested").mkdir(parents=True)
    (session_dir / "normal.txt").write_bytes(b"normal content")
    (session_dir / "nested/result.txt").write_bytes(b"nested content")

    outside = tmp_path / "outside-secret.txt"
    outside.write_text("outside secret", encoding="utf-8")
    (session_dir / "link.txt").symlink_to(outside)

    other_session = tmp_path / "WareHouse/session_zipother"
    other_session.mkdir(parents=True)
    other_file = other_session / "other.txt"
    other_file.write_text("other session secret", encoding="utf-8")
    os.link(other_file, session_dir / "hard.txt")

    response = client.get("/api/sessions/zipdeep/download")
    assert response.status_code == 200, response.text

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = set(archive.namelist())
        assert "session_zipdeep/normal.txt" in names
        assert "session_zipdeep/nested/result.txt" in names
        assert "session_zipdeep/link.txt" not in names
        assert "session_zipdeep/hard.txt" not in names
        assert archive.read("session_zipdeep/normal.txt") == b"normal content"
        assert b"outside secret" not in b"".join(archive.read(name) for name in names if not name.endswith("/"))

    empty_dir = tmp_path / "WareHouse/session_zipempty"
    empty_dir.mkdir(parents=True)
    empty_response = client.get("/api/sessions/zipempty/download")
    assert empty_response.status_code == 200, empty_response.text
    with zipfile.ZipFile(io.BytesIO(empty_response.content)) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == ["session_zipempty/"]


def test_zip_info_clamps_out_of_range_mtimes(tmp_path):
    lower = sessions._zip_info(
        "old.txt", SimpleNamespace(st_mtime=0, st_mode=0o100644)
    )
    upper = sessions._zip_info(
        "future.txt", SimpleNamespace(st_mtime=2**40, st_mode=0o100644)
    )
    assert lower.date_time[0] == 1980
    assert upper.date_time[0] == 2107

    session_dir = tmp_path / "WareHouse/session_zipmtime"
    session_dir.mkdir(parents=True)
    old_file = session_dir / "old.txt"
    old_file.write_bytes(b"old mtime")
    os.utime(old_file, (0, 0))
    archive_path = tmp_path / "old-mtime.zip"

    sessions._build_zip(session_dir, "session_zipmtime", archive_path)

    with zipfile.ZipFile(archive_path) as archive:
        assert archive.testzip() is None
        assert archive.read("session_zipmtime/old.txt") == b"old mtime"
        assert archive.getinfo("session_zipmtime/old.txt").date_time[0] >= 1980


# ---------------------------------------------------------------------------
# YAML resolver + run lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("yaml_file", ["", "   ", "bad\x00name.yaml"])
def test_workflow_run_rejects_empty_or_nul_yaml_without_path_leak(api, yaml_file):
    client, _ = api
    response = client.post(
        "/api/workflow/run",
        json={"yaml_file": yaml_file, "task_prompt": "test"},
    )

    assert response.status_code == 400, response.text
    assert "/app/yaml_instance" not in response.text
    assert "yaml_instance" not in response.text
    assert str(Path.cwd()) not in response.text
    assert "local_path" not in response.text


def test_workflow_run_rejects_directory_yaml_without_path_leak(api, tmp_path, monkeypatch):
    client, _ = api
    yaml_dir = tmp_path / "yaml_dir_target"
    yaml_dir.mkdir()
    monkeypatch.setattr(execute_sync, "YAML_DIR", yaml_dir)

    response = client.post(
        "/api/workflow/run",
        json={"yaml_file": str(yaml_dir), "task_prompt": "test"},
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "YAML file not found"
    assert str(yaml_dir) not in response.text
    assert "/app/yaml_instance" not in response.text


def test_workflow_run_accepts_absolute_demo_path(api, tmp_path, monkeypatch):
    client, _ = api

    async def fake_threadpool(*args, **kwargs):
        return SimpleNamespace(
            final_message=None,
            meta_info=SimpleNamespace(
                session_name="fake-session",
                yaml_file=str(DEMO),
                token_usage=None,
                output_dir=tmp_path,
            ),
        )

    monkeypatch.setattr(execute_sync, "run_in_threadpool", fake_threadpool)
    response = client.post(
        "/api/workflow/run",
        json={"yaml_file": str(DEMO), "task_prompt": "test"},
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "completed"
    assert payload["output_dir"] == str(tmp_path.resolve())


def test_resolve_workflow_path_confinement(tmp_path):
    yaml_dir = tmp_path / "yaml_instance"
    yaml_dir.mkdir()
    inside = yaml_dir / "inside.yaml"
    inside.write_text("name: inside\n", encoding="utf-8")

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside = outside_dir / "real.yaml"
    outside.write_text("name: outside\n", encoding="utf-8")
    link = yaml_dir / "link.yaml"
    link.symlink_to(outside)

    assert resolve_workflow_path("inside.yaml", allowed_roots=(yaml_dir,)) == inside.resolve()
    with pytest.raises(SecurityError):
        resolve_workflow_path("link.yaml", allowed_roots=(yaml_dir,))

    repo_root = REPO_ROOT / "yaml_instance"
    with pytest.raises(SecurityError):
        resolve_workflow_path(str(DEMO), allowed_roots=(yaml_dir,), allow_paths=True)
    assert (
        resolve_workflow_path(str(DEMO), allowed_roots=(yaml_dir, repo_root), allow_paths=True)
        == DEMO.resolve()
    )

    for bad in ("", "   ", "bad\x00name.yaml"):
        with pytest.raises(ValidationError):
            resolve_workflow_path(bad, allowed_roots=(yaml_dir,))
        with pytest.raises(ValidationError):
            resolve_workflow_path(bad, allowed_roots=(yaml_dir,), allow_paths=True)


def test_service_resolvers_reject_symlinked_workflow(tmp_path, monkeypatch):
    yaml_dir = tmp_path / "yaml_instance"
    yaml_dir.mkdir()
    outside = tmp_path / "outside.yaml"
    outside.write_text("name: outside\n", encoding="utf-8")
    (yaml_dir / "escape.yaml").symlink_to(outside)

    monkeypatch.setattr(workflow_run_service_module, "YAML_DIR", yaml_dir)
    monkeypatch.setattr(batch_run_service_module, "YAML_DIR", yaml_dir)

    manager = WebSocketManager()
    monkeypatch.setattr(manager, "_start_gc", lambda: None)
    with pytest.raises(SecurityError):
        manager.workflow_run_service._resolve_yaml_path("escape.yaml")
    with pytest.raises(SecurityError):
        BatchRunService._resolve_yaml_path("escape.yaml")

    started = asyncio.run(
        manager.workflow_run_service.start_workflow(
            "symlink_ws_session",
            "escape.yaml",
            "test",
            manager,
        )
    )
    assert started is False
    assert "symlink_ws_session" not in WorkflowRunService._run_generations


def test_concurrent_execute_yields_exactly_one_conflict(api, monkeypatch):
    client, manager = api
    session_id = "execute_concurrent_session"
    gate = threading.Event()
    calls: list[int] = []

    async def fake_start(*args, **kwargs):
        calls.append(1)
        await asyncio.to_thread(gate.wait, 5)

    monkeypatch.setattr(manager.workflow_run_service, "start_workflow", fake_start)
    payload = {
        "yaml_file": "demo_loop_counter.yaml",
        "task_prompt": "test",
        "session_id": session_id,
    }
    try:
        with client.websocket_connect(f"/ws?session_id={session_id}") as websocket:
            websocket.receive_json()
            first = client.post("/api/workflow/execute", json=payload)
            second = client.post("/api/workflow/execute", json=payload)

            assert first.status_code == 200, first.text
            assert second.status_code == 409, second.text
            assert "already running" in second.json()["detail"].lower()

            gate.set()
            assert wait_until(lambda: session_id not in WorkflowRunService._active_sessions)
            assert wait_until(lambda: len(calls) == 1)
    finally:
        gate.set()
        WorkflowRunService.release(session_id)


def test_cancel_keeps_reservation_until_first_task_finishes(api, monkeypatch):
    client, manager = api
    session_id = "execute_cancel_restart"
    manager.session_store.create_session(
        yaml_file="demo_loop_counter.yaml",
        task_prompt="test",
        session_id=session_id,
    )
    gate = threading.Event()
    calls: list[int] = []

    async def fake_start(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            await asyncio.to_thread(gate.wait, 5)

    monkeypatch.setattr(manager.workflow_run_service, "start_workflow", fake_start)
    payload = {
        "yaml_file": "demo_loop_counter.yaml",
        "task_prompt": "test",
        "session_id": session_id,
    }
    try:
        with client.websocket_connect(f"/ws?session_id={session_id}") as websocket:
            websocket.receive_json()
            first = client.post("/api/workflow/execute", json=payload)
            assert first.status_code == 200, first.text
            assert manager.workflow_run_service.request_cancel(session_id) is True

            while_alive = client.post("/api/workflow/execute", json=payload)
            assert while_alive.status_code == 409, while_alive.text
            assert session_id in WorkflowRunService._active_sessions

            gate.set()
            assert wait_until(lambda: session_id not in WorkflowRunService._active_sessions)
            restarted = client.post("/api/workflow/execute", json=payload)
            assert restarted.status_code == 200, restarted.text
            assert wait_until(lambda: session_id not in WorkflowRunService._active_sessions)
    finally:
        gate.set()
        WorkflowRunService.release(session_id)


@pytest.mark.parametrize("status", [SessionStatus.RUNNING, SessionStatus.WAITING_FOR_INPUT])
def test_start_workflow_refuses_active_session_without_generation(api, status):
    _, manager = api
    session_id = f"execute_active_{status.value.lower()}"
    manager.session_store.create_session(
        yaml_file="demo_loop_counter.yaml",
        task_prompt="test",
        session_id=session_id,
    )
    manager.session_store.update_session_status(session_id, status)
    WorkflowRunService._run_generations.pop(session_id, None)

    try:
        started = asyncio.run(
            manager.workflow_run_service.start_workflow(
                session_id,
                "demo_loop_counter.yaml",
                "test",
                manager,
            )
        )
        assert started is False
        assert session_id not in WorkflowRunService._run_generations
        assert manager.session_store.get_session(session_id).status is status
    finally:
        WorkflowRunService._run_generations.pop(session_id, None)


@pytest.mark.parametrize("stale_kind", ["session", "generation"])
def test_stale_completion_does_not_overwrite_current_session(api, monkeypatch, stale_kind):
    _, manager = api
    session_id = f"execute_stale_{stale_kind}"
    old_session = manager.session_store.create_session(
        yaml_file="demo_loop_counter.yaml",
        task_prompt="old",
        session_id=session_id,
    )
    WorkflowRunService._run_generations.pop(session_id, None)

    if stale_kind == "session":
        current = manager.session_store.create_session(
            yaml_file="demo_loop_counter.yaml",
            task_prompt="current",
            session_id=session_id,
        )
        generation = 1
        WorkflowRunService._run_generations[session_id] = generation
    else:
        current = old_session
        generation = 1
        WorkflowRunService._run_generations[session_id] = generation + 1

    loader = Mock(side_effect=AssertionError("stale completion loaded the workflow config"))
    monkeypatch.setattr(workflow_run_service_module, "load_config", loader)

    try:
        asyncio.run(
            manager.workflow_run_service._execute_workflow_async(
                session_id,
                old_session,
                generation,
                DEMO.resolve(),
                "stale prompt",
                manager,
                [],
                None,
            )
        )
        loader.assert_not_called()
        assert current.status is SessionStatus.IDLE
        assert current.results == {}
        assert current.message_buffer == []
    finally:
        WorkflowRunService._run_generations.pop(session_id, None)


def test_batch_lock_held_until_siblings_finish_after_send_failure(tmp_path, monkeypatch):
    import server.services.batch_run_service as batch_module

    monkeypatch.setattr(batch_module, "WARE_HOUSE_DIR", tmp_path / "WareHouse")
    session_id = "batch_lock_send_failure"

    class FailingWebSocket:
        def __init__(self):
            self.failed_started = asyncio.Event()
            self.messages = []

        async def send_message(self, sid, message):
            if message["type"] == "batch_task_started" and message["data"]["row_index"] == 0:
                self.failed_started.set()
                raise RuntimeError("websocket send failed")
            self.messages.append(message)

    def fake_single(self, *args, **kwargs):
        time.sleep(0.15)
        return {
            "duration_ms": 1,
            "token_usage": None,
            "graph_output": "",
            "results": {},
        }

    monkeypatch.setattr(BatchRunService, "_run_single_task", fake_single)
    tasks = [
        BatchTask(
            row_index=index,
            task_id=f"task-{index}",
            task_prompt="test",
            attachment_paths=[],
            vars_override={},
        )
        for index in range(3)
    ]
    assert BatchRunService.try_acquire(session_id)

    async def scenario():
        service = BatchRunService()
        websocket = FailingWebSocket()
        run = asyncio.create_task(
            service.run_batch(session_id, "demo_loop_counter.yaml", tasks, websocket, max_parallel=3)
        )
        await asyncio.wait_for(websocket.failed_started.wait(), timeout=2)
        assert not run.done()
        assert BatchRunService.try_acquire(session_id) is False
        await run
        assert BatchRunService.try_acquire(session_id) is True
        return websocket

    websocket = None
    try:
        websocket = asyncio.run(scenario())
    finally:
        BatchRunService.release(session_id)

    assert any(message["type"] == "batch_task_failed" for message in websocket.messages)


def test_batch_emits_terminal_failure_and_releases_lock(tmp_path, monkeypatch):
    import server.services.batch_run_service as batch_module

    monkeypatch.setattr(batch_module, "WARE_HOUSE_DIR", tmp_path / "WareHouse")
    session_id = "batch_terminal_failure"

    def fake_single(self, *args, **kwargs):
        return {"duration_ms": 1, "token_usage": None, "graph_output": "", "results": {}}

    def broken_outputs(self, sid, rows):
        raise RuntimeError("disk full")

    monkeypatch.setattr(BatchRunService, "_run_single_task", fake_single)
    monkeypatch.setattr(BatchRunService, "_write_batch_outputs", broken_outputs)

    class CollectingWebSocket:
        def __init__(self):
            self.messages = []

        async def send_message(self, sid, message):
            self.messages.append(message)

    tasks = [
        BatchTask(
            row_index=0,
            task_id="task-0",
            task_prompt="test",
            attachment_paths=[],
            vars_override={},
        )
    ]
    assert BatchRunService.try_acquire(session_id)

    async def scenario():
        websocket = CollectingWebSocket()
        with pytest.raises(RuntimeError):
            await BatchRunService().run_batch(
                session_id, "demo_loop_counter.yaml", tasks, websocket, max_parallel=1
            )
        return websocket

    try:
        websocket = asyncio.run(scenario())
        assert BatchRunService.try_acquire(session_id) is True
    finally:
        BatchRunService.release(session_id)

    assert websocket.messages[-1]["type"] == "batch_failed"
    assert "disk full" in websocket.messages[-1]["data"]["error"]


def test_attachment_local_path_stays_out_of_client_payloads(tmp_path):
    ref = AttachmentRef(
        attachment_id="local-path-ref",
        name="x.txt",
        local_path=str(tmp_path / "x.txt"),
    )
    assert "local_path" not in ref.to_dict(include_local_path=False)
    assert ref.to_dict()["local_path"].endswith("x.txt")

    message = Message(
        role=MessageRole.USER,
        content=[
            MessageBlock(type=MessageBlockType.FILE, attachment=ref),
        ],
    )
    public = message.to_dict(include_data=False, include_local_path=False)
    assert "local_path" not in json.dumps(public)
    persisted = AttachmentRecord(ref=ref).to_dict()
    assert persisted["ref"]["local_path"].endswith("x.txt")
    assert "local_path" not in AttachmentRecord(ref=ref).to_dict(include_local_path=False)["ref"]


def test_execute_unknown_session_returns_400_with_detail(api):
    client, _ = api
    response = client.post(
        "/api/workflow/execute",
        json={
            "yaml_file": "demo_loop_counter.yaml",
            "task_prompt": "test",
            "session_id": "missing-session",
        },
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Session not connected"


def test_batch_attachment_paths_are_confined_to_session_workspace(tmp_path, monkeypatch):
    import server.services.batch_run_service as batch_module

    monkeypatch.setattr(batch_module, "WARE_HOUSE_DIR", tmp_path / "WareHouse")
    session_id = "batch_attachment_confine"
    session_root = tmp_path / "WareHouse" / session_directory_name(session_id)
    attachment_dir = session_root / "code_workspace/attachments"
    attachment_dir.mkdir(parents=True)
    inside = attachment_dir / "input.txt"
    inside.write_text("inside", encoding="utf-8")

    outside = tmp_path / "escape-file.txt"
    outside.write_text("outside", encoding="utf-8")
    escape_link = session_root / "escape-link.txt"
    escape_link.symlink_to(outside)
    (tmp_path / "WareHouse" / "escape").write_text("escape target", encoding="utf-8")

    assert BatchRunService._confine_attachment_paths(session_id, [str(inside)]) == [
        str(inside.resolve())
    ]
    assert BatchRunService._confine_attachment_paths(
        session_id, ["code_workspace/attachments/input.txt"]
    ) == [str(inside.resolve())]

    for bad in ("/etc/passwd", "../escape", str(escape_link)):
        with pytest.raises(ValidationError):
            BatchRunService._confine_attachment_paths(session_id, [bad])


def test_batch_task_failed_for_foreign_attachment_without_copy(tmp_path, monkeypatch):
    import server.services.batch_run_service as batch_module

    monkeypatch.setattr(batch_module, "WARE_HOUSE_DIR", tmp_path / "WareHouse")
    session_id = "batch_attachment_reject"

    class RecordingWebSocket:
        def __init__(self):
            self.messages = []

        async def send_message(self, sid, message):
            self.messages.append(message)

    task = BatchTask(
        row_index=0,
        task_id="foreign",
        task_prompt="test",
        attachment_paths=["/etc/passwd"],
        vars_override={},
    )

    async def scenario():
        websocket = RecordingWebSocket()
        await BatchRunService().run_batch(
            session_id,
            "demo_loop_counter.yaml",
            [task],
            websocket,
            max_parallel=1,
        )
        return websocket

    websocket = asyncio.run(scenario())

    failed = [m for m in websocket.messages if m["type"] == "batch_task_failed"]
    assert failed, websocket.messages
    assert "attachment" in failed[0]["data"]["error"].lower()
    session_root = tmp_path / "WareHouse" / session_directory_name(session_id)
    assert not (session_root / "code_workspace/attachments").exists()
    assert not any(path.name == "passwd" for path in session_root.rglob("*"))


# ---------------------------------------------------------------------------
# Uploads, middleware and function catalog
# ---------------------------------------------------------------------------


@pytest.fixture
def middleware_api(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    manager = WebSocketManager()
    monkeypatch.setattr(manager, "_start_gc", lambda: None)
    monkeypatch.setattr(state, "websocket_manager", manager)
    app = FastAPI()
    init_app(app)
    with TestClient(app) as client:
        yield client, manager


def test_oversized_content_length_is_rejected_with_correlation_id(middleware_api, monkeypatch):
    client, _ = middleware_api
    monkeypatch.setattr(server_settings, "MAX_UPLOAD_BYTES", 32)
    monkeypatch.setattr(server_settings, "MAX_BATCH_BYTES", 64)

    upload_limit = str(32 + 1024 * 1024 + 1)
    upload = client.post(
        "/api/uploads/oversize",
        content=b"x",
        headers={
            "content-type": "multipart/form-data; boundary=boundary",
            "content-length": upload_limit,
            "X-Correlation-ID": "upload-correlation",
        },
    )
    assert upload.status_code == 413, upload.text
    assert upload.json()["detail"] == "Uploaded file is too large"
    assert upload.headers["X-Correlation-ID"] == "upload-correlation"

    batch_limit = str(64 + 1024 * 1024 + 1)
    batch = client.post(
        "/api/workflows/batch",
        content=b"x",
        headers={
            "content-type": "multipart/form-data; boundary=boundary",
            "content-length": batch_limit,
            "X-Correlation-ID": "batch-correlation",
        },
    )
    assert batch.status_code == 413, batch.text
    assert batch.json()["detail"] == "Batch file is too large"
    assert batch.headers["X-Correlation-ID"] == "batch-correlation"


def test_missing_or_garbage_content_length_does_not_500(middleware_api):
    client, _ = middleware_api

    garbage = client.post(
        "/api/workflow/run",
        json={"yaml_file": "", "task_prompt": "test"},
        headers={"content-length": "not-a-number"},
    )
    assert garbage.status_code == 400, garbage.text
    assert garbage.json()["detail"] == "Filename cannot be empty"

    missing = client.post(
        "/api/workflow/run",
        content=iter([b'{"yaml_file": "", ', b'"task_prompt": "test"}']),
        headers={"content-type": "application/json"},
    )
    assert missing.status_code == 400, missing.text
    assert missing.json()["detail"] == "Filename cannot be empty"

    request = SimpleNamespace(
        method="POST",
        headers={},
        url=SimpleNamespace(path="/api/uploads/anything"),
        state=SimpleNamespace(),
    )
    missing_header = middleware_module._oversized_body_response(request)
    assert missing_header is not None and missing_header.status_code == 411
    request.headers = {"content-length": "garbage"}
    invalid_header = middleware_module._oversized_body_response(request)
    assert invalid_header is not None and invalid_header.status_code == 400


def test_chunked_upload_without_content_length_is_refused(middleware_api):
    client, _ = middleware_api

    response = client.post(
        "/api/uploads/anything",
        content=iter([b"x" * 16]),
        headers={"content-type": "multipart/form-data; boundary=boundary"},
    )
    assert response.status_code == 411, response.text
    assert "Content-Length" in response.json()["detail"]

    batch = client.post(
        "/api/workflows/batch",
        content=iter([b"x" * 16]),
        headers={"content-type": "multipart/form-data; boundary=boundary"},
    )
    assert batch.status_code == 411, batch.text


def test_early_rejections_keep_cors_headers(middleware_api, monkeypatch):
    client, _ = middleware_api
    monkeypatch.setattr(server_settings, "MAX_UPLOAD_BYTES", 32)

    response = client.post(
        "/api/uploads/oversize",
        content=b"x",
        headers={
            "content-type": "multipart/form-data; boundary=boundary",
            "content-length": str(32 + 1024 * 1024 + 1),
            "Origin": "http://localhost:5173",
        },
    )
    assert response.status_code == 413, response.text
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"



def test_middleware_rejects_bad_content_type_and_encoded_traversal(middleware_api):
    client, _ = middleware_api

    octet_stream = client.post(
        "/api/uploads/whatever",
        content=b"binary",
        headers={
            "content-type": "application/octet-stream",
            "X-Correlation-ID": "octet-correlation",
        },
    )
    assert octet_stream.status_code == 400, octet_stream.text
    assert octet_stream.status_code != 500
    assert "Content-Type" in octet_stream.json()["detail"]
    assert octet_stream.headers["X-Correlation-ID"] == "octet-correlation"

    traversal = client.get(
        "/api/uploads/a%2e%2e/b",
        headers={"X-Correlation-ID": "traversal-correlation"},
    )
    assert traversal.status_code == 400, traversal.text
    assert traversal.json()["detail"] == "Invalid path"
    assert traversal.headers["X-Correlation-ID"] == "traversal-correlation"


def test_middleware_allows_normal_json_and_multipart_requests(middleware_api, tmp_path, monkeypatch):
    client, manager = middleware_api

    async def fake_threadpool(*args, **kwargs):
        return SimpleNamespace(
            final_message=None,
            meta_info=SimpleNamespace(
                session_name="middleware-session",
                yaml_file=str(DEMO),
                token_usage=None,
                output_dir=tmp_path,
            ),
        )

    monkeypatch.setattr(execute_sync, "run_in_threadpool", fake_threadpool)
    json_response = client.post(
        "/api/workflow/run",
        json={"yaml_file": str(DEMO), "task_prompt": "test"},
    )
    assert json_response.status_code == 200, json_response.text
    assert json_response.headers.get("X-Correlation-ID")

    session_id = "middleware_upload_session"
    manager.session_store.create_session(
        yaml_file="demo_loop_counter.yaml",
        task_prompt="test",
        session_id=session_id,
    )
    multipart = client.post(
        f"/api/uploads/{session_id}",
        files={"file": ("hello.txt", b"hello", "text/plain")},
    )
    assert multipart.status_code == 200, multipart.text
    payload = multipart.json()
    assert payload["attachment_id"]
    assert payload["name"] == "hello.txt"
    assert payload["size"] == len(b"hello")
    assert "local_path" not in payload


def test_function_catalog_readers_never_see_empty_snapshot(tmp_path, monkeypatch):
    def alpha() -> str:
        return "alpha"

    def beta() -> str:
        return "beta"

    class SlowFunctionManager:
        def reload_functions(self):
            time.sleep(0.005)

        def list_functions(self):
            return {"alpha": alpha, "beta": beta}

    functions_dir = tmp_path / "functions"
    functions_dir.mkdir()
    catalog = FunctionCatalog(functions_dir)
    monkeypatch.setattr(
        function_catalog_module,
        "get_function_manager",
        lambda _path: SlowFunctionManager(),
    )
    catalog.refresh()
    assert catalog.list_function_names() == ["alpha", "beta"]

    observed_empty: list[list[str]] = []
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            names = catalog.list_function_names()
            if names != ["alpha", "beta"]:
                observed_empty.append(names)

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        for _ in range(20):
            catalog.refresh()
    finally:
        stop.set()
        thread.join(timeout=2)

    assert observed_empty == []
    assert not thread.is_alive()


def test_function_catalog_refresh_handles_missing_and_empty_directories(tmp_path):
    missing = FunctionCatalog(tmp_path / "missing-functions")
    missing.refresh()
    assert missing.list_function_names() == []
    assert isinstance(missing.load_error, ValueError)

    empty_dir = tmp_path / "empty-functions"
    empty_dir.mkdir()
    empty = FunctionCatalog(empty_dir)
    empty.refresh()
    assert empty.list_function_names() == []
    assert empty.load_error is None
