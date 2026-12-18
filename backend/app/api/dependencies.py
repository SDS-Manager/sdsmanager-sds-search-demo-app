from fastapi import Depends, HTTPException, Request
from fastapi.security import APIKeyHeader
from starlette import status

from app.core.config import settings
from app.services.sds_service import SDSService


API_KEY_HEADER = "X-SDS-SEARCH-ACCESS-API-KEY"


def resolve_api_key(
    api_key_from_header: str | None, origin: str | None
) -> str | None:
    """The key a request may use, or None. Shared with UploadGuard."""
    if api_key_from_header:
        return api_key_from_header

    if settings.SDS_API_KEY and (
        origin in settings.CORS_ORIGINS or settings.CORS_ORIGINS[0] == "*"
    ):
        return settings.SDS_API_KEY
    return None


def get_api_key(
    request: Request,
    api_key_from_header: str = Depends(
        APIKeyHeader(name=API_KEY_HEADER, auto_error=False)
    ),
) -> str:
    api_key = resolve_api_key(
        api_key_from_header, request.headers.get("origin")
    )
    if api_key:
        return api_key
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)


def get_sds_service(api_key: str = Depends(get_api_key)):
    return SDSService(sds_api_key=api_key)


sds_service_dependency = Depends(get_sds_service)
