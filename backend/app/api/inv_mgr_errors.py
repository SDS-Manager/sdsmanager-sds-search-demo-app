"""App-level error handlers for the INV MGR API (DIMA-11408).

`/inv-mgr/*` answers every error as `{"message": "<CODE>", "details": {}}`.
FastAPI handlers are app-wide, so each handler checks the path and hands
every other path to the handler it had before: `/sds/*` is unchanged.
"""

import logging
import math
import time

from fastapi import FastAPI
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette import status
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.exceptions.inv_mgr import (
    FORBIDDEN,
    ID_NOT_FOUND,
    INVALID_REQUEST,
    KEY_MISSING,
    NOT_FOUND,
    RATE_LIMITED,
    UNAVAILABLE,
    InvMgrAPIError,
)
from app.throttling import is_inv_mgr_path, limiter

logger = logging.getLogger(__name__)

# Public code for a gateway-side HTTPException (unknown path, wrong
# method, ...) on /inv-mgr/. Other 4xx are INVALID_REQUEST. A 404 here is
# a path that matches no route; an unknown id or token is ID_NOT_FOUND,
# raised as InvMgrAPIError.
INV_MGR_FILES_PREFIX = "/inv-mgr/v1/files/"
_HTTP_STATUS_MESSAGES = {
    status.HTTP_401_UNAUTHORIZED: KEY_MISSING,
    status.HTTP_403_FORBIDDEN: FORBIDDEN,
    status.HTTP_404_NOT_FOUND: NOT_FOUND,
    status.HTTP_429_TOO_MANY_REQUESTS: RATE_LIMITED,
}


def inv_mgr_error_response(
    status_code: int,
    message: str,
    details: dict | None = None,
    headers: dict | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"message": message, "details": details or {}},
        headers=headers,
    )


async def inv_mgr_error_handler(
    request: Request, exc: InvMgrAPIError
) -> JSONResponse:
    # Failed keys are counted where they are known (FailedKeyGuard), not
    # here.
    headers = {"Retry-After": exc.retry_after} if exc.retry_after else None
    return inv_mgr_error_response(
        exc.status_code, exc.message, exc.details, headers
    )


def _field(exc: RequestValidationError) -> str | None:
    errors = exc.errors()
    if not errors:
        return None
    loc = [str(part) for part in errors[0].get("loc", ())]
    # ("body", "ids", 0) -> "ids.0"; a missing body stays "body".
    return ".".join(loc[1:] or loc) or None


async def validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    if not is_inv_mgr_path(request):
        return await request_validation_exception_handler(request, exc)
    field = _field(exc)
    return inv_mgr_error_response(
        status.HTTP_400_BAD_REQUEST,
        INVALID_REQUEST,
        {"field": field} if field else {},
    )


async def http_error_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    if not is_inv_mgr_path(request):
        return await http_exception_handler(request, exc)
    if exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
        status_code, message = status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE
    else:
        status_code = exc.status_code
        message = _HTTP_STATUS_MESSAGES.get(status_code, INVALID_REQUEST)
        # At or past files/ the path is a token (empty, `abc/def`).
        path = request.scope.get("path", "")
        if message == NOT_FOUND and (
            path.startswith(INV_MGR_FILES_PREFIX)
            or path == INV_MGR_FILES_PREFIX.rstrip("/")
        ):
            message = ID_NOT_FOUND
    return inv_mgr_error_response(
        status_code, message, headers=getattr(exc, "headers", None)
    )


def _seconds_left(request: Request, exc: RateLimitExceeded) -> str:
    """Seconds until the slowapi window that refused the call resets."""
    try:
        item, args = request.state.view_rate_limit
        reset_at = limiter.limiter.get_window_stats(item, *args)[0]
        return str(max(1, math.ceil(reset_at - time.time())))
    except Exception:
        return str(exc.limit.limit.get_expiry())


async def rate_limit_exceeded_handler(
    request: Request, exc: RateLimitExceeded
):
    """On /inv-mgr/, the routes' slowapi limit only applies to a call
    without the key header, and the key check refuses that one first; this
    branch keeps the envelope for a route without the key check."""
    if not is_inv_mgr_path(request):
        return _rate_limit_exceeded_handler(request, exc)
    retry_after = _seconds_left(request, exc)
    return inv_mgr_error_response(
        status.HTTP_429_TOO_MANY_REQUESTS,
        RATE_LIMITED,
        {"limit": "ip"},
        {"Retry-After": retry_after},
    )


def inv_mgr_internal_error_response(
    request: Request, exc: Exception
) -> JSONResponse:
    """For the app's 500 handler: never the exception text on /inv-mgr/."""
    logger.exception("INV MGR API: unhandled error")
    return inv_mgr_error_response(
        status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE
    )


def register_inv_mgr_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(InvMgrAPIError, inv_mgr_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
