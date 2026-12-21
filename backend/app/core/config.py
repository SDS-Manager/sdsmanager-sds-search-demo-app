from typing import List
from urllib.parse import urlsplit

from dotenv import load_dotenv
from pydantic import BaseSettings, PositiveInt, validator

# Load environment variables from .env file
load_dotenv()


class Settings(BaseSettings):
    CORS_ORIGINS: List[str]
    CORS_ALLOW_CREDENTIALS: bool
    CORS_ALLOW_METHODS: List[str]
    CORS_ALLOW_HEADERS: List[str]
    SDS_API_URL: str
    SDS_API_KEY: str | None = None
    SDS_API_TIMEOUT: int = 120
    # Shared secret proving to the upstream SDS API that a request comes
    # from this gateway; unlocks the wish-list-gated `hazardous` block on
    # /sds/details/. Unset = block stays disabled end to end.
    SDS_GATEWAY_SECRET: str | None = None
    SECRET_KEY: str
    VALUE_LIMIT: int = 100
    REDIS_HOST: str | None = None
    REDIS_PORT: int | None = None
    REDIS_DB: int | None = None
    REDIS_PASSWORD: str | None = None
    SDS_MAX_FILE_SIZE: int = 5242880  # Default to 5 MB
    # INV MGR API (DIMA-11408): calls that fail the key check (401
    # KEY_MISSING / KEY_INVALID) allowed per client IP before the gateway
    # answers 429 without calling upstream. Default = the per-IP limit
    # every /sds route uses (`@limiter.limit("5/minute")` in api/sds.py).
    INV_MGR_FAILED_KEY_RATE_LIMIT: str = "5/minute"
    # INV MGR API: this gateway's public origin, e.g.
    # https://api.sdsmanager.com, the only origin `downloadLink` is built
    # from. REQUIRED wherever the gateway is not reached on localhost:
    # empty, POST /inv-mgr/v1/products/sds answers 503 there. An https
    # origin with no path (http only for localhost / 127.0.0.1); any
    # other value stops the app at start.
    PUBLIC_BASE_URL: str = ""
    # INV MGR API: largest JSON body the gateway reads (POST
    # /products/sds). Over it: 400.
    INV_MGR_MAX_JSON_BODY_BYTES: int = 65536
    INV_MGR_LARGE_REQUESTS_PER_PROCESS: PositiveInt = 2
    INV_MGR_INVALID_ADD_TOKEN_ALERT_THRESHOLD: PositiveInt = 30
    # INV MGR API: largest PDF POST /products/by-pdf takes. Default =
    # sdsadmin's SDS_DOWNLOAD_MAX_BYTES (25 MB, inventory/utils.py), the
    # limit sdsadmin applies to the same file. The whole multipart body
    # may be this plus INV_MGR_MAX_JSON_BODY_BYTES (part headers,
    # boundaries, `locationId`). Over it: 400, nothing sent upstream.
    INV_MGR_MAX_PDF_BYTES: int = 25 * 1024 * 1024
    # INV MGR API: largest JSON body POST /product-lists reads. A call may
    # send as many rows as the plan's SDS limit; a row of maximum-length
    # fields is about 5 KB of JSON. Default = INV_MGR_MAX_PDF_BYTES, the
    # largest body the gateway already reads for one call. Over it: 400.
    INV_MGR_MAX_PRODUCT_LIST_BODY_BYTES: int = 25 * 1024 * 1024
    # INV MGR API: upstream read timeout of POST /products/by-url only,
    # which fetches the URL inside the request. Keep it a little above
    # the longest time the backend may take to answer that call.
    INV_MGR_BY_URL_TIMEOUT: int = 130

    @validator("PUBLIC_BASE_URL")
    def _public_base_url_is_an_origin(cls, value: str) -> str:
        if not value:
            return ""
        url = urlsplit(value)
        local = url.hostname in ("localhost", "127.0.0.1")
        scheme_ok = url.scheme == "https" or (url.scheme == "http" and local)
        if (
            not scheme_ok
            or not url.hostname
            # Reading a malformed port raises ValueError, also refused.
            or url.port == 0
            or url.username is not None
            or url.query
            or url.fragment
            or url.path not in ("", "/")
        ):
            raise ValueError(
                "PUBLIC_BASE_URL must be an https origin with no path, "
                "e.g. https://api.example.com"
            )
        return value


settings = Settings()
