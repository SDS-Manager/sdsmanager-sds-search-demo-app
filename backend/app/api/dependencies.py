import hmac
from typing import AsyncIterator

from fastapi import Depends, HTTPException, Request
from fastapi.security import APIKeyHeader
from starlette import status

from app.clients.inv_mgr_api_client import InvMgrAPIClient
from app.core.config import settings
from app.exceptions.inv_mgr import (
    INVALID_REQUEST,
    KEY_INVALID,
    KEY_MISSING,
    InvMgrAPIError,
)
from app.services.sds_service import SDSService
from app.throttling import INV_MGR_KEY_HEADER, FailedKeyGuard


def get_api_key(
    request: Request,
    api_key_from_header: str = Depends(
        APIKeyHeader(name="X-SDS-SEARCH-ACCESS-API-KEY", auto_error=False)
    ),
) -> str:
    if api_key_from_header:
        return api_key_from_header

    if settings.SDS_API_KEY and (
        request.headers.get("origin") in settings.CORS_ORIGINS
        or settings.CORS_ORIGINS[0] == "*"
    ):
        return settings.SDS_API_KEY
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)


def get_sds_service(api_key: str = Depends(get_api_key)):
    return SDSService(sds_api_key=api_key)


sds_service_dependency = Depends(get_sds_service)


# INV MGR API (DIMA-11408). Header only: never the query string. The demo
# key settings.SDS_API_KEY is never used, whatever the origin, and is
# refused when sent.
inv_mgr_api_key_header = APIKeyHeader(
    name=INV_MGR_KEY_HEADER,
    scheme_name="InvMgrApiKey",
    description="Your personal INV MGR API key.",
    auto_error=False,
)


# Request scope key under which an INV MGR API route puts the query
# parameters it declares (app.api.inv_mgr.InvMgrRoute).
INV_MGR_QUERY_NAMES = "inv_mgr.query_names"


def check_query_params(request: Request) -> None:
    """400 INVALID_REQUEST naming the first query parameter the route does
    not declare (alphabetically, as sdsadmin), then the first declared one
    sent twice, as the client sent it. A route declares nothing unless it
    opts in, so by default any query parameter is refused."""
    names = request.scope.get(INV_MGR_QUERY_NAMES, ())
    query = request.query_params
    unknown = sorted(set(query.keys()) - set(names))
    if unknown:
        raise InvMgrAPIError(
            status.HTTP_400_BAD_REQUEST, INVALID_REQUEST, {"field": unknown[0]}
        )
    for name in names:
        if len(query.getlist(name)) > 1:
            raise InvMgrAPIError(
                status.HTTP_400_BAD_REQUEST, INVALID_REQUEST, {"field": name}
            )


def _is_demo_key(api_key: str) -> bool:
    demo_key = settings.SDS_API_KEY
    return bool(demo_key) and hmac.compare_digest(
        api_key.encode(), demo_key.encode()
    )


async def get_inv_mgr_client(
    request: Request,
    api_key_from_header: str | None = Depends(inv_mgr_api_key_header),
) -> AsyncIterator[InvMgrAPIClient]:
    api_key = (api_key_from_header or "").strip()
    guard = FailedKeyGuard(request, api_key or None)
    # Over the failed-key limit is refused before anything else, so a
    # good key from that IP waits too and upstream is not called.
    guard.check()
    if not api_key:
        guard.settle(KEY_MISSING)
        raise InvMgrAPIError(status.HTTP_401_UNAUTHORIZED, KEY_MISSING)
    # The demo key is never a customer key here, and never goes upstream.
    if _is_demo_key(api_key):
        guard.settle(KEY_INVALID)
        raise InvMgrAPIError(status.HTTP_401_UNAUTHORIZED, KEY_INVALID)
    # After the key checks (401 first), before upstream and the body.
    check_query_params(request)
    guard.admit()
    try:
        yield InvMgrAPIClient(api_key, guard)
    finally:
        guard.release()


inv_mgr_client_dependency = Depends(get_inv_mgr_client)
