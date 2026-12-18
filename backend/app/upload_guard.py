"""Checks on POST /sds/upload/ that run before the body is parsed.

FastAPI parses the whole form (python-multipart + Starlette) before the
route's dependencies run, so the API-key check and the file limits come
too late to protect the parser (DIMA-11482). This ASGI middleware runs
first and refuses, without reading the body:

- requests that get_api_key would refuse anyway (403),
- bodies that are not multipart/form-data (415); a file can only be sent
  as multipart, so such a request can never succeed on this route,
- bodies larger than the route can legitimately need (413), by
  Content-Length and by counting streamed bytes (chunked bodies).
"""

from starlette import status
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.dependencies import API_KEY_HEADER, resolve_api_key
from app.api.sds import MAX_UPLOAD_FILES
from app.core.config import settings

UPLOAD_PATH = "/sds/upload"
# Form fields on the route besides `file`: sku, upc_ean, product_code,
# private_import, email.
UPLOAD_FORM_FIELDS = 5
# python-multipart 0.0.32 refuses a part with more than 8 header lines of
# more than 4224 bytes each, so 8 * 4224 bytes is the most framing a part
# can carry; it also covers the short text values of the form fields.
PART_OVERHEAD_BYTES = 8 * 4224


def max_upload_body_bytes() -> int:
    """20 files at SDS_MAX_FILE_SIZE plus framing for every part.

    Default: 20 * 5,242,880 + (20 + 5) * 33,792 = 105,702,400 bytes.
    """
    parts = MAX_UPLOAD_FILES + UPLOAD_FORM_FIELDS
    return (
        MAX_UPLOAD_FILES * settings.SDS_MAX_FILE_SIZE
        + parts * PART_OVERHEAD_BYTES
    )


def _refuse(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail})


class UploadGuardMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"].rstrip("/") != UPLOAD_PATH
        ):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if not resolve_api_key(
            headers.get(API_KEY_HEADER), headers.get("origin")
        ):
            response = _refuse(status.HTTP_403_FORBIDDEN, "Forbidden")
            await response(scope, receive, send)
            return

        media_type = headers.get("content-type", "").split(";")[0]
        if media_type.strip().lower() != "multipart/form-data":
            response = _refuse(
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                "Send the upload as multipart/form-data",
            )
            await response(scope, receive, send)
            return

        limit = max_upload_body_bytes()
        too_large = f"Request body exceeds {limit} bytes"
        content_length = headers.get("content-length")
        if content_length is not None:
            try:
                declared = int(content_length)
            except ValueError:
                declared = -1
            if declared < 0:
                response = _refuse(
                    status.HTTP_400_BAD_REQUEST, "Invalid Content-Length"
                )
                await response(scope, receive, send)
                return
            if declared > limit:
                response = _refuse(
                    status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, too_large
                )
                await response(scope, receive, send)
                return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # An HTTPException passes through FastAPI's body
                    # parsing unchanged and becomes the 413 response.
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=too_large,
                    )
            return message

        await self.app(scope, limited_receive, send)
