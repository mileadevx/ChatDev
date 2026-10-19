# Attachment & Artifact API Guide

> Audience: operators integrating directly with backend REST/WS endpoints. The Web UI already handles most scenarios.

Attachments are files that can be uploaded, downloaded, or registered during a session. Artifacts are events emitted when attachments change so clients can listen in real time. This guide summarizes the REST endpoints, WebSocket mirrors, and storage policies.

## 1. Upload & List
### 1.1 Upload file
`POST /api/uploads/{session_id}`
- Headers: `Content-Type: multipart/form-data`
- Form field: `file`
- Response:
  ```json
  {
    "attachment_id": "att_bxabcd",
    "name": "spec.md",
    "mime_type": "text/markdown",
    "size": 12345
  }
  ```
- Files land in `WareHouse/session_<session_id>/code_workspace/attachments/` and are recorded in `attachments_manifest.json`.

### 1.2 List attachments
`GET /api/uploads/{session_id}`
- Returns `{"attachments": {<attachment_id>: {...}}}`; each record contains the attachment reference (ID, file name, `mime_type`, size) and `extra` metadata such as `source`.

### 1.3 Reference in execution requests
- `POST /api/workflow/execute` or WebSocket `human_input` payloads can include `attachments: ["att_xxx"]`. For the REST endpoint, `task_prompt` is a required field but may be empty when attachments are supplied; `human_input` accepts attachments without text.

## 2. Artifact Events & Downloads
### 2.1 Real-time artifact events
Artifacts are announced only over the session WebSocket. Each `artifact_created` message batches one or more events:
```json
{
  "type": "artifact_created",
  "data": {
    "session_id": "session-id",
    "events": [
      {
        "event_id": "0f9c...",
        "sequence": 1,
        "node_id": "python_runner",
        "attachment_id": "att_456",
        "file_name": "result.json",
        "relative_path": "code_workspace/result.json",
        "workspace_path": "/…/WareHouse/session_<session_id>/code_workspace/result.json",
        "mime_type": "application/json",
        "size": 2048,
        "sha256": "<sha256-hex>",
        "data_uri": null,
        "created_at": 1732699900.0,
        "change_type": "created",
        "extra": {}
      }
    ]
  }
}
```
There is no REST polling endpoint. Connect the WebSocket before or while the workflow runs and keep the events you receive. To recover state after a reconnect, call `GET /api/uploads/{session_id}` and the per-artifact `meta` route below.

### 2.2 Download a single artifact
`GET /api/sessions/{session_id}/artifacts/{artifact_id}`
- Query: `mode=meta|stream` (default `meta`), `download=true|false` (default `false`).
- `mode=meta` → metadata only (no server-side local path is exposed); `mode=stream` → file content. Use `download=true` with `mode=stream` for `Content-Disposition: attachment`; file names are RFC 5987 encoded, so non-ASCII names download correctly.
- `meta` inlines files up to 20 MiB as `data_uri`; larger files return `data_uri: null`, so use `mode=stream` for them.
- Downloads are confined to the requesting session's workspace. A record that resolves outside it (another session, a symlink, a hardlink, or a non-regular file) returns **404**, and the file is read from an already-verified handle so it cannot be swapped mid-request.

### 2.3 Download an entire session
`GET /api/sessions/{session_id}/download`
- Packages `WareHouse/session_<session_id>/` into a zip for batch download. Symlinks and hardlinked files are excluded, and entries are verified to stay inside the session directory.

## 3. File Lifecycle
1. Upload stage: files go under `code_workspace/attachments/`, and the manifest stores the attachment reference plus `extra` fields such as `source`, `origin`, and `session_id`; workspace-scanned artifacts add `relative_path` and `hook`, plus `node_id` when emitted by a node.
2. Python nodes/tools can call `AttachmentStore.register_file()` to turn workspace files into attachments; `WorkspaceArtifactHook` syncs events.
3. By default we retain all attachments for post-run downloads. Set `MAC_AUTO_CLEAN_ATTACHMENTS=1` to delete the `attachments/` directory after the session completes.
4. WareHouse zip downloads do **not** delete originals; schedule your own archival/cleanup jobs.

## 4. Size & Security
- **Size limits**: enforced in the backend. Uploads over `MAC_MAX_UPLOAD_BYTES` (default 50 MiB) return **413**; batch CSV uploads over `MAC_MAX_BATCH_BYTES` (default 10 MiB) return **413**. Keep the reverse-proxy body limit slightly higher than the backend cap.
- **Concurrency limits**: `max_parallel` outside `1..MAC_MAX_BATCH_PARALLEL` (default 16) returns **400**. `POST /api/workflows/batch` allows one active batch per session and returns **409** for a second; `POST /api/workflow/execute` returns **409** while that session is running or waiting for human input, including while a cancelled run is still winding down. These two guards are independent, and `POST /api/workflow/run` is not session-guarded.
- **Batch CSV `attachments`**: values remain file paths, but each must resolve inside the session workspace (`WareHouse/session_<session_id>/`); uploaded files under `code_workspace/attachments/` are accepted, relative paths are resolved against the workspace, and absolute paths outside it, `..`, and escaping symlinks fail that row instead of copying the file.
- **Error responses**: `400` for invalid session IDs on upload/download/batch, unknown sessions on upload/batch, malformed batch CSV, out-of-range `max_parallel`, or a non-JSON/non-multipart body on API write endpoints; `403` when `/download` rejects a symlinked session root, or `POST /api/workflow/run` rejects an out-of-root YAML path or attachment; `404` for unknown sessions on artifact/download routes, unknown artifacts, missing files, or artifact paths outside the session workspace; `413` for size-cap violations (rejected from `Content-Length` before the body is parsed), `411` for uploads that send no `Content-Length` at all (chunked bodies are refused rather than spooled); `409` for the concurrency guards above.
- **File types**: MIME detection controls `MessageBlockType` (image/audio/video/file); filter on the `mime_type` field of events or artifact metadata.
- **Virus/sensitive data**: Clients should pre-scan uploads; you can also trigger scanning services after save.
- **Permissions**: Attachment APIs require the session ID. In production guard with proxy-layer auth or internal JWT checks to prevent unauthorized downloads.

## 5. FAQ
| Issue | Mitigation |
| --- | --- |
| Upload 413 Payload Too Large | Raise `MAC_MAX_UPLOAD_BYTES` (or `MAC_MAX_BATCH_BYTES` for batch CSV) and the proxy `client_max_body_size`; confirm disk quota. |
| Download link 404 | Check `session_id` spelling (allowed chars: letters/digits/`_-`), confirm the session hasn’t been purged, and confirm the artifact path is inside the session workspace. |
| Missing artifact events | The WebSocket must be connected while the workflow runs; after a reconnect, reload state from `GET /api/uploads/{session_id}`. |
| 409 on execute or batch | The session is already running or waiting for human input (`execute`) or already has an active batch (`batch`); wait for it to finish and retry. |
| Attachment not visible in Python node | Verify `code_workspace/attachments/` hasn’t been cleaned and `_context[python_workspace_root]` is correct. |

## 6. Client Patterns
- **Web UI**: Subscribe to the session WebSocket and refresh lists on `artifact_created`; offer a “download all” button once nodes finish.
- **CLI/automation**: After runs complete, call `/download` for the zip; to fetch one file, call the per-artifact `stream` route.
- **Test rigs**: Script the upload/download flow to validate proxy limits, size caps and CORS before shipping.
