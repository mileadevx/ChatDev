# 附件与工件 API 指南

**说明**：此文档面向高级用户，一般场景下无需直接调用附件/工件 API，前端会自行处理。

附件（Attachment）是 Session 生命周期内可上传、下载、由节点注册的文件；工件（Artifact）是对附件事件的抽象，用于实时监听。本文档汇总 REST/WS 接口及存储策略。

## 1. 上传与列举
### 1.1 上传文件
`POST /api/uploads/{session_id}`
- **Headers**：`Content-Type: multipart/form-data`
- **Form 字段**：`file`（单个文件）。
- **响应**：
  ```json
  {
    "attachment_id": "att_bxabcd",
    "name": "spec.md",
    "mime_type": "text/markdown",
    "size": 12345
  }
  ```
- 文件保存到 `WareHouse/session_<session_id>/code_workspace/attachments/`，并记录在 `attachments_manifest.json`。

### 1.2 列举附件
`GET /api/uploads/{session_id}`
- 返回 `{"attachments": {<attachment_id>: {...}}}`；每条记录包含附件引用（ID、文件名、`mime_type`、大小）以及 `extra` 元数据（如 `source`）。

### 1.3 在执行请求中引用
- `POST /api/workflow/execute` 或 WebSocket `human_input` 消息中可带 `attachments: ["att_xxx"]`。REST 接口仍要求提供 `task_prompt` 字段，但在带附件时可以为空；`human_input` 允许只带附件、不带文本。

## 2. 工件事件与下载
### 2.1 实时事件
工件仅通过 Session WebSocket 推送。每条 `artifact_created` 消息可批量包含多个事件：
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
不再提供 REST 轮询接口。请在运行前或运行中连接 WebSocket 并保存收到的事件；断线重连后可用 `GET /api/uploads/{session_id}` 与单个工件的 `meta` 接口恢复状态。

### 2.2 下载单个工件
`GET /api/sessions/{session_id}/artifacts/{artifact_id}`
- Query：`mode=meta|stream`（默认 `meta`），`download=true|false`（默认 `false`）。
- **meta**：仅返回元数据（不暴露服务器本地路径）；**stream**：返回文件内容。`mode=stream` 配合 `download=true` 时返回 `Content-Disposition: attachment`；文件名采用 RFC 5987 编码，中文文件名可正常下载。
- **meta** 对不超过 20 MiB 的文件内联 `data_uri`；更大的文件返回 `data_uri: null`，请改用 `mode=stream`。
- 下载被限制在发起请求的 Session 工作区内。解析后位于工作区之外的记录（其他 Session、符号链接、硬链接或非普通文件）一律返回 **404**；文件从已校验的句柄读取，请求过程中无法被替换。

### 2.3 打包下载 Session
`GET /api/sessions/{session_id}/download`
- 将 `WareHouse/session_<session_id>/` 打包为 zip，供一次性下载。符号链接与硬链接文件会被排除，且每个条目都会校验是否仍位于 Session 目录内。

## 3. 文件生命周期
1. 上传：写入 `code_workspace/attachments/`，manifest 保存附件引用及 `extra` 字段（如 `source`、`origin`、`session_id`）；workspace 扫描产生的工件会记录 `relative_path`、`hook`，由节点产生时还会记录 `node_id`。
2. Python 节点或工具可调用 `AttachmentStore.register_file()` 把 workspace 文件注册为附件；`WorkspaceArtifactHook` 会将其同步到事件流。
3. 默认保留所有附件，便于运行结束后下载。如果希望自动清理，设置 `MAC_AUTO_CLEAN_ATTACHMENTS=1`（只在 Session 完成后删除 `attachments/` 目录）。
4. WareHouse 打包下载不会删除原文件，需要额外策略（cron/job）做归档或清空。

## 4. 大小与安全建议
- **大小限制**：已由后端强制。上传超过 `MAC_MAX_UPLOAD_BYTES`（默认 50 MiB）返回 **413**；批量 CSV 超过 `MAC_MAX_BATCH_BYTES`（默认 10 MiB）返回 **413**。反向代理的 body 限制仍应设置得略高于后端上限。
- **并发限制**：`max_parallel` 超出 `1..MAC_MAX_BATCH_PARALLEL`（默认 16）返回 **400**。`POST /api/workflows/batch` 每个 Session 同时只允许一个批量任务，第二次返回 **409**；Session 正在运行或等待人工输入时 `POST /api/workflow/execute` 返回 **409**，已取消但仍在收尾的运行同样计入。这两个限制相互独立，且 `POST /api/workflow/run` 不受 Session 并发保护。
- **批量 CSV 的 `attachments`**：仍使用文件路径，但每个路径必须解析到 Session 工作区（`WareHouse/session_<session_id>/`）内；`code_workspace/attachments/` 下的已上传文件可用，相对路径按工作区解析；工作区外的绝对路径、`..` 和越界符号链接只会让该行失败，文件不会被复制。
- **错误码**：`400`：上传/下载/批量接口的 Session ID 格式无效、上传/批量接口的 Session 不存在、批量 CSV 格式错误、`max_parallel` 超出范围，或 API 写接口使用了非 JSON、非 multipart 的请求体；`403`：`/download` 拒绝符号链接形式的 Session 根目录，或 `POST /api/workflow/run` 拒绝越界的 YAML 路径/附件；`404`：工件/下载接口的 Session 不存在、工件或文件不存在，或工件路径位于 Session 工作区之外；`413`：超过上述大小限制（会在解析请求体之前按 `Content-Length` 拒绝）；`411`：上传请求未带 `Content-Length`（分块传输会被直接拒绝，避免先落盘再判断）；`409`：触发上述并发限制。
- **文件类型**：基于 MIME 推断 `MessageBlockType`（image/audio/video/file）；客户端可按事件或工件元数据中的 `mime_type` 字段过滤。
- **病毒/敏感信息**：上传前由客户端自查；必要时在保存后触发扫描服务。
- **权限**：Attachment API 依赖 Session ID；生产部署应在代理层或 JWT 内部校验调用者身份，避免越权下载。

## 5. 常见问题
| 问题 | 排查步骤 |
| --- | --- |
| 上传 413 Payload Too Large | 调整 `MAC_MAX_UPLOAD_BYTES`（批量 CSV 为 `MAC_MAX_BATCH_BYTES`）与代理 `client_max_body_size`，确认磁盘配额 |
| 下载链接 404 | 确认 `session_id` 拼写（仅允许字母/数字/`_-`），确认 Session 未清理，且工件路径位于 Session 工作区内 |
| 工件事件缺失 | WebSocket 必须在工作流运行期间连接；重连后通过 `GET /api/uploads/{session_id}` 重新加载状态 |
| 执行或批量返回 409 | Session 正在运行或等待人工输入（`execute`）或已有活跃批量任务（`batch`）；等待其结束后重试 |
| 附件未在 Python 节点可见 | 检查 `code_workspace/attachments/` 是否被清理、或 `_context['python_workspace_root']` 是否正确 |

## 6. 客户端实现建议
- Web UI：订阅 Session WebSocket，收到 `artifact_created` 后刷新列表；在节点成功后提供“下载全部”按钮。
- CLI/自动化：在运行结束后调用 `/download` 拉取 zip；仅需单个文件时调用工件的 `stream` 接口。
- 测试环境：可通过脚本模拟上传/下载流程，确保反向代理、大小限制和 CORS 配置正确。
