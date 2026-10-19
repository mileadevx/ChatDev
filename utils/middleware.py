"""Custom middleware for the DevAll workflow system."""

import uuid
from typing import Callable, Awaitable
from fastapi import Request, FastAPI
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import time
import re
import os

from utils.structured_logger import get_server_logger, LogType
from utils.exceptions import SecurityError

from server import settings

# Multipart framing (boundaries, headers, other form fields) adds bytes beyond
# the payload; allow a small margin before rejecting from Content-Length.
_BODY_SIZE_OVERHEAD_BYTES = 1024 * 1024


async def correlation_id_middleware(request: Request, call_next: Callable):
    """Add correlation ID to requests for tracing."""
    correlation_id = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
    request.state.correlation_id = correlation_id
    
    start_time = time.time()
    response = await call_next(request)
    duration = time.time() - start_time
    
    # Log the request and response
    logger = get_server_logger()
    logger.log_request(
        request.method,
        str(request.url),
        correlation_id=correlation_id,
        path=request.url.path,
        query_params=dict(request.query_params),
        client_host=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent")
    )
    
    logger.log_response(
        response.status_code,
        duration,
        correlation_id=correlation_id,
        content_length=response.headers.get("content-length")
    )
    
    # Add correlation ID to response headers
    response.headers["X-Correlation-ID"] = correlation_id
    
    return response


def _validation_error_response(request: Request, detail: str, status_code: int = 400) -> JSONResponse:
    """Build a response for middleware validation failures.

    Middleware runs outside FastAPI's exception handlers, so raising
    ``HTTPException`` here would surface as a 500. Return a JSON response
    instead while keeping the correlation ID on it.
    """

    correlation_id = (
        getattr(request.state, "correlation_id", None)
        or request.headers.get("X-Correlation-ID")
        or str(uuid.uuid4())
    )
    request.state.correlation_id = correlation_id
    response = JSONResponse(status_code=status_code, content={"detail": detail})
    response.headers["X-Correlation-ID"] = correlation_id
    return response


def _body_size_limit(method: str, path: str) -> tuple[int, str] | None:
    if method not in {"POST", "PUT", "PATCH"}:
        return None
    if path.startswith("/api/uploads/"):
        return settings.MAX_UPLOAD_BYTES, "Uploaded file is too large"
    if path in {"/api/workflows/batch", "/api/workflows/batch/"}:
        return settings.MAX_BATCH_BYTES, "Batch file is too large"
    return None


def _oversized_body_response(request: Request) -> JSONResponse | None:
    limit = _body_size_limit(request.method, request.url.path)
    if limit is None:
        return None
    raw_length = request.headers.get("content-length")
    if raw_length is None:
        # Without a declared length the body can stream past any cap and be
        # spooled to disk before a route sees it, so refuse up front.
        return _validation_error_response(
            request,
            "Content-Length header is required for uploads",
            status_code=411,
        )
    try:
        content_length = int(raw_length)
    except (TypeError, ValueError):
        return _validation_error_response(
            request, "Invalid Content-Length header", status_code=400
        )
    if content_length < 0:
        return _validation_error_response(
            request, "Invalid Content-Length header", status_code=400
        )
    max_bytes, detail = limit
    if content_length > max_bytes + _BODY_SIZE_OVERHEAD_BYTES:
        return _validation_error_response(request, detail, status_code=413)
    return None


async def security_middleware(request: Request, call_next: Callable):
    """Security middleware to validate requests."""
    oversized = _oversized_body_response(request)
    if oversized is not None:
        return oversized

    # Validate content type for JSON endpoints
    if request.url.path.startswith("/api/") and request.method in ["POST", "PUT", "PATCH"]:
        content_type = request.headers.get("content-type", "").lower()
        if not content_type.startswith("application/json") and request.method != "GET":
            # Skip validation for file uploads
            if not content_type.startswith("multipart/form-data"):
                return _validation_error_response(
                    request,
                    "Content-Type must be application/json for API endpoints",
                )

    # Validate file paths to prevent path traversal
    # Check URL path for suspicious patterns
    path = request.url.path
    if ".." in path or "./" in path:
        # Use a more thorough check
        if re.search(r"(\.{2}[/\\])|([/\\]\.{2})", path):
            correlation_id = (
                getattr(request.state, "correlation_id", None)
                or request.headers.get("X-Correlation-ID")
                or str(uuid.uuid4())
            )
            request.state.correlation_id = correlation_id
            logger = get_server_logger()
            logger.log_security_event(
                "PATH_TRAVERSAL_ATTEMPT",
                f"Suspicious path detected: {path}",
                correlation_id=correlation_id
            )
            return _validation_error_response(request, "Invalid path")

    response = await call_next(request)
    return response


async def rate_limit_middleware(request: Request, call_next: Callable):
    """Rate limiting middleware (basic implementation)."""
    # This is a simple rate limiting implementation
    # In production, you would use Redis or other storage for tracking
    # This is just a placeholder for now
    response = await call_next(request)
    return response


def add_cors_middleware(app: FastAPI) -> None:
    """Configure and attach CORS middleware."""
    # Dev defaults; override via CORS_ALLOW_ORIGINS (comma-separated)
    default_origins = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
    env_origins = os.getenv("CORS_ALLOW_ORIGINS")
    if env_origins:
        origins = [o.strip() for o in env_origins.split(",") if o.strip()]
        origin_regex = None
    else:
        origins = default_origins
        # Helpful in dev: allow localhost/127.0.0.1 on any port
        origin_regex = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_origin_regex=origin_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Correlation-ID"],
        max_age=600,
    )


def add_middleware(app: FastAPI):
    """Add all middleware to the FastAPI application."""
    # Later registrations wrap earlier ones, so CORS is attached last to stay
    # outermost and also cover early validation responses from the middlewares.
    app.middleware("http")(correlation_id_middleware)
    app.middleware("http")(security_middleware)
    # app.middleware("http")(rate_limit_middleware)  # Enable if needed

    # Attach CORS last to handle preflight requests and allow origins.
    add_cors_middleware(app)

    return app
