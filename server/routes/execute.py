import asyncio

from fastapi import APIRouter, HTTPException

from server.models import WorkflowRequest
from server.services.background_tasks import track
from server.services.session_store import SessionStatus
from server.state import ensure_known_session
from utils.exceptions import ValidationError, WorkflowExecutionError
from utils.structured_logger import get_server_logger, LogType

router = APIRouter()


@router.post("/api/workflow/execute")
async def execute_workflow(request: WorkflowRequest):
    try:
        manager = ensure_known_session(request.session_id, require_connection=True)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    session = manager.session_store.get_session(request.session_id)
    if session and session.status in (SessionStatus.RUNNING, SessionStatus.WAITING_FOR_INPUT):
        raise HTTPException(status_code=409, detail="Session is already running")
    log_level = None

    if not manager.workflow_run_service.try_acquire(request.session_id):
        raise HTTPException(status_code=409, detail="Session is already running")

    async def _run_workflow() -> None:
        try:
            await manager.workflow_run_service.start_workflow(
                request.session_id,
                request.yaml_file,
                request.task_prompt,
                manager,
                attachments=request.attachments,
                log_level=log_level,
            )
        finally:
            manager.workflow_run_service.release(request.session_id)

    try:
        task = asyncio.create_task(_run_workflow())
    except Exception as exc:
        manager.workflow_run_service.release(request.session_id)
        logger = get_server_logger()
        logger.log_exception(exc, "Failed to start workflow execution")
        raise WorkflowExecutionError(f"Failed to start workflow: {exc}") from exc

    track(task)

    logger = get_server_logger()
    logger.info(
        "Workflow execution started",
        log_type=LogType.WORKFLOW,
        session_id=request.session_id,
        yaml_file=request.yaml_file,
        task_prompt_length=len(request.task_prompt or ""),
    )

    return {
        "status": "started",
        "session_id": request.session_id,
        "message": "Workflow execution started",
    }
