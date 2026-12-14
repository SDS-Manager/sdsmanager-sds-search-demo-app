import logging
from threading import BoundedSemaphore
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.responses import RedirectResponse
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.api.inv_mgr import (
    InvMgrTrailingSlashMiddleware,
    finish_inv_mgr_openapi,
)
from app.api.inv_mgr import router as inv_mgr_api_router
from app.api.inv_mgr_errors import (
    inv_mgr_internal_error_response,
    register_inv_mgr_exception_handlers,
)
from app.api.sds import router as sds_api_router
from app.clients.inv_mgr_api_client import InvMgrAPIClient
from app.clients.sds_api_client import SDSAPIClient
from app.core.config import settings
from app.exceptions.sds_api import SDSBadRequestException
from app.throttling import is_inv_mgr_path, limiter

# Defence in depth for /sds/upload/, which uses the framework parser
# (by-pdf does not): python-multipart's warnings can carry the client's
# bytes (CVE-2024-53981, fixed in the pinned 0.0.32, see
# requirements.txt). A logging level only, no response changes.
for _multipart_logger in ("multipart", "python_multipart"):
    logging.getLogger(_multipart_logger).setLevel(logging.ERROR)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.SDS_API_KEY:
        SDSAPIClient.get_or_create_client(settings.SDS_API_KEY)
    yield
    await SDSAPIClient.close_all_clients()
    await InvMgrAPIClient.close()


OPENAPI_TAGS = [
    {
        "name": "SDS Database API",
        "description": (
            "Search the global SDS database and read extracted SDS data. "
            "Header `X-SDS-SEARCH-ACCESS-API-KEY`."
        ),
    },
    {
        "name": "INV MGR API",
        "description": (
            "Your Inventory Manager library, as the user who owns the key. "
            "Header `X-INV-MGR-API-KEY` (a personal key). Errors are "
            '`{"message": "<CODE>", "details": {}}`. A path that is not '
            "an INV MGR API route is 404 `NOT_FOUND`; an unknown id or "
            "file token is 404 `ID_NOT_FOUND`. A query parameter or body "
            "field a route does not list is 400 `INVALID_REQUEST` naming "
            "it in `details.field`."
        ),
    },
]


app = FastAPI(
    lifespan=lifespan,
    title="SDS Search Service",
    description="The SDS Manager API is designed to streamline the search process for Safety Data Sheets (SDS). This powerful tool allows users to efficiently locate SDS documents by querying product names, CAS numbers, or supplier details. The API ensures that users have quick access to critical safety information, helping maintain compliance with safety regulations. Its robust search capabilities enable integration into various systems, making it an essential resource for industries that handle hazardous materials. <p><b>You should to fill API key first in Authorize button.<b/><p>",
    docs_url="/docs",
    openapi_tags=OPENAPI_TAGS,
)
app.state.limiter = limiter
# Rate-limit, validation and HTTP errors: path-checked, so only /inv-mgr/
# changes; the INV MGR API's own errors.
register_inv_mgr_exception_handlers(app)


class InvMgrLargeRequestLimit:
    """Reserve a slot through the final ASGI response send."""
    paths = {
        "/inv-mgr/v1/products/sds",
        "/inv-mgr/v1/products/by-pdf",
        "/inv-mgr/v1/product-lists",
    }

    def __init__(self, app):
        self.app = app
        self.slots = BoundedSemaphore(settings.INV_MGR_LARGE_REQUESTS_PER_PROCESS)

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"].rstrip("/") not in self.paths
        ):
            return await self.app(scope, receive, send)
        if not self.slots.acquire(blocking=False):
            busy = JSONResponse(
                {"message": "UNAVAILABLE", "details": {}}, status_code=503,
                headers={"Retry-After": "1"},
            )
            return await busy(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            self.slots.release()


app.add_middleware(InvMgrLargeRequestLimit)
app.add_middleware(InvMgrTrailingSlashMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=settings.CORS_ALLOW_CREDENTIALS,
    allow_methods=settings.CORS_ALLOW_METHODS,
    allow_headers=settings.CORS_ALLOW_HEADERS,
)

app.include_router(sds_api_router, tags=["SDS Database API"])
app.include_router(inv_mgr_api_router, tags=["INV MGR API"])

_default_openapi = app.openapi


def openapi() -> dict:
    # /inv-mgr/ answers 400, not 422: drop the generated 422 there only,
    # and put back the null fields FastAPI drops from the examples.
    if app.openapi_schema is None:
        finish_inv_mgr_openapi(_default_openapi())
    return app.openapi_schema


app.openapi = openapi


@app.exception_handler(500)
async def internal_exception_handler(request: Request, exc: Exception):
    if is_inv_mgr_path(request):
        return inv_mgr_internal_error_response(request, exc)
    return JSONResponse(
        status_code=500,
        content=jsonable_encoder(
            {"detail": f"Internal Server Error: {str(exc)}"}
        ),
    )


@app.exception_handler(SDSBadRequestException)
async def bad_request_exception_handler(
    request: Request, exc: SDSBadRequestException
):
    return JSONResponse(
        status_code=400, content=jsonable_encoder({"detail": str(exc)})
    )


@app.get("/")
def get_root():
    """
    The API root, redirects to docs.

    :returns: Redirection to the docs page.
    """
    return RedirectResponse(url="docs/")


@app.get("/api/docs")
@app.get("/api/docs/")
def get_legacy_docs():
    """
    Legacy docs path that was shared with API customers; the real
    Swagger UI lives at /docs. Kept as a redirect so old links work
    regardless of whether the edge routes /api/* to this app or to
    the SPA (which carries the same redirect client-side).

    :returns: Redirection to the docs page.
    """
    return RedirectResponse(url="/docs")
