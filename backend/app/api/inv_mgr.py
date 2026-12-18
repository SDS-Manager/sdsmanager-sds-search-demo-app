"""INV MGR API routes (DIMA-11408): `/inv-mgr/v1/*`, a thin client of
sdsadmin's `/api/public/inv-mgr-api/v1/*`. Errors are rendered by
app.api.inv_mgr_errors from InvMgrAPIError."""

import copy
import json
import logging
import re
import uuid

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.dependencies.utils import get_flat_dependant
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError
from starlette import status
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.dependencies import INV_MGR_QUERY_NAMES, inv_mgr_client_dependency
from app.api.inv_mgr_multipart import (
    FILE_PART,
    TOO_LARGE,
    pdf_upload_boundary,
    read_pdf_upload,
)
from app.clients.inv_mgr_api_client import (
    InvMgrAPIClient,
    UpstreamFileResponse,
)
from app.core.config import settings
from app.exceptions.inv_mgr import (
    ALREADY_IN_LOCATION,
    ID_NOT_FOUND,
    INVALID_REQUEST,
    PLAN_LIMIT_REACHED,
    PRODUCT_ARCHIVED,
    SEARCH_QUOTA_EXCEEDED,
    UPSTREAM_TIMEOUT,
    InvMgrAPIError,
    unavailable,
)
from app.schemas.inv_mgr import (
    AUDIT_LOGS_EXAMPLE,
    EXAMPLE_SDS_ID,
    LOCATIONS_EXAMPLE,
    PRODUCT_LIST_CREATED_EXAMPLE,
    PRODUCT_LIST_EXAMPLE,
    PRODUCT_LIST_ROWS_EXAMPLE,
    PRODUCT_LIST_UPLOAD_EXAMPLE,
    PRODUCT_LISTS_EXAMPLE,
    PRODUCT_SDS_EXAMPLE,
    PRODUCTS_EXAMPLE,
    RESTRICTED_LIST_HITS_EXAMPLE,
    RISK_ASSESSMENT_DETAIL_EXAMPLE,
    RISK_ASSESSMENTS_EXAMPLE,
    SDS_REQUEST_CREATED_EXAMPLE,
    SDS_REQUEST_EXAMPLE,
    SDS_REQUEST_MATCH_EXAMPLE,
    SDS_REQUESTS_EXAMPLE,
    SDS_SEARCH_EXAMPLE,
    SUBSTITUTION_EXAMPLE,
    SUBSTITUTION_STATUS_DOC,
    SUBSTITUTIONS_EXAMPLE,
    UPLOAD_PROCESSING_EXAMPLE,
    UPLOAD_SUCCEEDED_EXAMPLE,
    AuditEntrySchema,
    EmptyBodySchema,
    InvMgrBodySchema,
    InvMgrErrorSchema,
    InvMgrListSchema,
    InvMgrSchema,
    LocationCreateBodySchema,
    LocationSchema,
    LocationUpdateBodySchema,
    MeSchema,
    NewerSdsBodySchema,
    ProductBySdsIdBodySchema,
    ProductByUrlBodySchema,
    ProductListItemSchema,
    ProductListRowSchema,
    ProductListSchema,
    ProductListUploadBodySchema,
    ProductLocationBodySchema,
    ProductSdsBodySchema,
    ProductSdsSchema,
    ProductUpdateBodySchema,
    QueryBool,
    QueryInt,
    RestrictedListHitSchema,
    RiskAssessmentDetailSchema,
    RiskAssessmentSchema,
    SdsIdInput,
    SdsRequestCreateBodySchema,
    SdsRequestMatchBodySchema,
    SdsRequestMatchSchema,
    SdsRequestSchema,
    SdsSearchSchema,
    SubstitutionSchema,
    UploadStatusSchema,
    public_audit_changes,
)
from app.throttling import INV_MGR_PATH_PREFIX, limiter

logger = logging.getLogger(__name__)


def _error(description: str) -> dict:
    return {"model": InvMgrErrorSchema, "description": description}


def _answer(schema, body: object):
    """An upstream success body through its public schema. A body that
    does not fit is 503 UNAVAILABLE, logged at error level with the
    schema's name only, never the body."""
    try:
        return schema.parse_obj(body)
    except ValidationError:
        logger.error(
            "INV MGR API: upstream answer does not fit %s",
            getattr(schema, "__name__", "the schema"),
        )
        raise unavailable()


# A file token: the character class and length of sdsadmin's
# `files/<token>/` URL pattern (inv_mgr_api/router.py).
FILE_TOKEN = re.compile(r"[A-Za-z0-9_\-:.]{1,1024}")
# `download_link` as sdsadmin sends it.
UPSTREAM_FILE_LINK = re.compile(r"files/(?P<token>[^/]+)/?")
# Headers of an upstream file answer that reach the caller.
FILE_HEADERS = ("Content-Type", "Content-Disposition")
# The forwarded body of POST /products/sds when none was sent: sdsadmin
# answers IDS_MISSING.
NO_IDS = {"ids": None}
# Hosts on which PUBLIC_BASE_URL may be empty: a `downloadLink` is then
# built from the request's own base URL.
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "testserver"})


# Errors any INV MGR API route can answer. Routes that take ids add
# NOT_FOUND_RESPONSE.
INV_MGR_ERROR_RESPONSES = {
    400: _error("`INVALID_REQUEST`, with `details.field`."),
    401: _error("`KEY_MISSING` or `KEY_INVALID`."),
    403: _error(
        "`PERSONAL_KEY_REQUIRED`, `KEY_INACTIVE` (`details.reason`), "
        "`PLAN_REQUIRED`, `SCOPE_REQUIRED` (`details.requiredScope`) "
        "or `FORBIDDEN`."
    ),
    429: _error(
        "`RATE_LIMITED`, with `details.limit` and a `Retry-After` header."
    ),
    503: _error("`UNAVAILABLE`. Retry later; `Retry-After` when known."),
}
NOT_FOUND_RESPONSE = {
    404: _error("`ID_NOT_FOUND`, with `details.ids` when known."),
}
# The heavy routes: sdsadmin charges them all to one bucket per company.
HEAVY_LIMIT = (
    "A heavy route. All heavy routes share one limit per company (all keys "
    "together): `POST /products/sds`, `POST /products/by-url`, "
    "`POST /products/by-pdf`, `POST /product-lists`, "
    "`GET /restricted-list-hits` and `GET /audit-logs`. By default that is "
    "10 calls per 3 minutes per company for all of them together (the rate "
    "can differ per company), on top of the usual limits: over it is 429 "
    "`RATE_LIMITED` with `details.limit` `heavy` and `Retry-After`."
)
LIST_BAD_REQUEST_RESPONSE = {
    400: _error(
        "`INVALID_REQUEST` (`details.field`), or `LIMIT_TOO_HIGH` when "
        "`limit` is above 200 (`details.field`, `details.max`)."
    ),
}


class InvMgrRoute(APIRoute):
    """An INV MGR API route. The query parameters it declares (`Query`
    parameters, by their public alias) go into the request scope, and the
    key dependency refuses any other one, or one sent twice, with 400
    INVALID_REQUEST naming it (app.api.dependencies.check_query_params).
    A route without `Query` parameters takes none. Checked after the key
    (401 first) and before the body is read or upstream is called: a
    typo in a filter name would otherwise answer the whole, unfiltered
    list (and on `GET /sds-search`, `page=2` a new, counted search)."""

    def get_route_handler(self):
        handler = super().get_route_handler()
        names = tuple(
            dict.fromkeys(
                param.alias
                for param in get_flat_dependant(self.dependant).query_params
            )
        )

        async def route_handler(request: Request) -> Response:
            request.scope[INV_MGR_QUERY_NAMES] = names
            return await handler(request)

        return route_handler


router = APIRouter(prefix="/inv-mgr/v1", route_class=InvMgrRoute)


QUERY_RULE = (
    "Any other query parameter, or one sent twice, is 400 "
    "`INVALID_REQUEST` naming it in `details.field`."
)
NO_QUERY_RULE = (
    "Takes no query parameter: any, or one sent twice, is 400 "
    "`INVALID_REQUEST` naming it in `details.field`."
)


@router.get(
    "/me",
    summary="The key and its user",
    description=(
        "Who this key acts as, and the scopes it was granted. Every active "
        "personal key may call it. Also the user's rights in the app "
        "(`permissions`), the company's plan and library counts, the "
        "30-day add quota shared with the MCP API (`add*`) and the monthly "
        "global search balance (`globalSearch*`). Counts are company-wide. "
        "A field is null while SDS Manager does not send it yet.\n\n"
        + NO_QUERY_RULE
    ),
    response_model=MeSchema,
    responses={
        200: {
            "content": {
                "application/json": {
                    "example": MeSchema.Config.schema_extra["example"]
                }
            }
        },
        **INV_MGR_ERROR_RESPONSES,
    },
)
@limiter.limit("5/minute")
async def me(
    request: Request,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    return _answer(MeSchema, await client.get("me/"))


def _present(params: dict) -> dict:
    """Only the parameters the caller sent, under sdsadmin's names."""
    return {name: value for name, value in params.items() if value is not None}


LIST_PAGING = (
    "Paged with `limit` (default 100, at most 200) and `cursor`: pass "
    "`nextCursor` from the previous page while `hasMore` is true. A cursor "
    "only continues the query it came from, with the same key and filters; "
    "`limit` may change between pages. " + QUERY_RULE
)


@router.get(
    "/locations",
    summary="Locations the key's user can access",
    description=(
        "Every location the key's user can access, archived and deleted "
        "ones left out, sorted by `id`. `path` and `locationsInPath` give "
        "the chain from the first ancestor the user can access down to the "
        "location itself; a parent the user cannot access is never named, "
        "and `parentId` is then null.\n\n" + LIST_PAGING
    ),
    response_model=InvMgrListSchema[LocationSchema],
    responses={**INV_MGR_ERROR_RESPONSES, **LIST_BAD_REQUEST_RESPONSE},
)
@limiter.limit("5/minute")
async def locations(
    request: Request,
    limit: QueryInt
    | None = Query(None, description="Page size, 1 to 200. Default 100."),
    cursor: str
    | None = Query(None, description="`nextCursor` from the previous page."),
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    params = _present({"limit": limit, "cursor": cursor})
    return _answer(
        InvMgrListSchema[LocationSchema],
        await client.get("locations/", params=params),
    )


@router.get(
    "/products",
    summary="Products in the library",
    description=(
        "The products in the key's user's locations: a summary per product, "
        "without SDS sections (use `POST /products/sds` for the "
        "document). Products waiting for approval and SDS requests without "
        "an SDS are not listed.\n\n"
        "Sorted by `updatedAt`, then `id`; products without `updatedAt` come "
        "last. `updatedAt` changes on edit, archive and move, not when a "
        "newer SDS appears: poll `hasNewerVersion=true` for that. For a "
        "delta sync, pass the newest `updatedAt` you have seen as "
        "`updatedAfter`, with `includeArchived=true` so archived products "
        "show up. `updatedAfter` means at or after that instant. A product "
        "changed in the last few seconds may not be listed yet; it is on a "
        "later page or the next sync. A product changed during a walk can "
        "come again on a later page: keep the newest copy of an `id`.\n\n"
        "`sdsId` and `newerSdsId` are opaque tokens, different on every "
        "response for the same SDS. Do not compare them; compare "
        "`revisionDate` (or `pdfMd5` on the document) to see whether an SDS "
        "changed.\n\n" + LIST_PAGING
    ),
    response_model=InvMgrListSchema[ProductListItemSchema],
    responses={
        **INV_MGR_ERROR_RESPONSES,
        **LIST_BAD_REQUEST_RESPONSE,
        **NOT_FOUND_RESPONSE,
    },
)
@limiter.limit("5/minute")
async def products(
    request: Request,
    location_id: QueryInt
    | None = Query(
        None,
        alias="locationId",
        description=(
            "Only this location, not its children. Unknown or not "
            "accessible: 404 `ID_NOT_FOUND`."
        ),
    ),
    search: str
    | None = Query(None, description="Search this library only. Not capped."),
    has_newer_version: QueryBool
    | None = Query(
        None,
        alias="hasNewerVersion",
        description="Only products with (true) or without (false) a newer "
        "SDS.",
    ),
    include_archived: QueryBool
    | None = Query(
        None,
        alias="includeArchived",
        description="Also list archived products. Default false.",
    ),
    sku: str
    | None = Query(
        None,
        description="Comma-separated; matches when one value equals one of "
        "the product's values. Case-insensitive.",
    ),
    ean: str | None = Query(None, description="As `sku`."),
    upc: str | None = Query(None, description="As `sku`."),
    external_system_id: str
    | None = Query(None, alias="externalSystemId", description="As `sku`."),
    updated_after: str
    | None = Query(
        None,
        alias="updatedAfter",
        description=(
            "`YYYY-MM-DD` (midnight UTC) or an ISO-8601 datetime (no offset "
            "means UTC). Products updated at or after this instant."
        ),
    ),
    cursor: str
    | None = Query(None, description="`nextCursor` from the previous page."),
    limit: QueryInt
    | None = Query(None, description="Page size, 1 to 200. Default 100."),
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    params = _present(
        {
            "location_id": location_id,
            "search": search,
            "has_newer_version": has_newer_version,
            "include_archived": include_archived,
            "sku": sku,
            "ean": ean,
            "upc": upc,
            "external_system_id": external_system_id,
            "updated_after": updated_after,
            "cursor": cursor,
            "limit": limit,
        }
    )
    return _answer(
        InvMgrListSchema[ProductListItemSchema],
        await client.get("products/", params=params),
    )


def _body_too_large() -> InvMgrAPIError:
    return InvMgrAPIError(
        status.HTTP_400_BAD_REQUEST, INVALID_REQUEST, {"field": "body"}
    )


def _check_declared_length(request: Request, limit: int) -> None:
    """400 INVALID_REQUEST (`body`) when `Content-Length` is over `limit`
    or not a number. Reads nothing."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            too_large = int(declared) > limit
        except ValueError:
            too_large = True
        if too_large:
            raise _body_too_large()


async def _read_body(request: Request, limit: int | None = None) -> bytes:
    """The request body, at most `limit` (default
    INV_MGR_MAX_JSON_BODY_BYTES): checked against `Content-Length` first,
    then while reading (a chunk that would pass the limit is refused
    before it is kept)."""
    if limit is None:
        limit = settings.INV_MGR_MAX_JSON_BODY_BYTES
    _check_declared_length(request, limit)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise _body_too_large()
        body += chunk
    return bytes(body)


def _sds_batch_body(raw: bytes) -> dict:
    """The body sdsadmin gets: `{"ids": ...}` of a JSON object, so
    sdsadmin decides what is valid (IDS_MISSING, LIMIT_TOO_HIGH,
    INVALID_REQUEST with `field: ids`). Malformed JSON, JSON nested too
    deep to parse, or JSON that is not an object is 400 INVALID_REQUEST
    here; so is any other field (`details.field`, the first
    alphabetically)."""
    if not raw.strip():
        return NO_IDS
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise InvMgrAPIError(status.HTTP_400_BAD_REQUEST, INVALID_REQUEST)
    unknown = sorted(set(body) - {"ids"})
    if unknown:
        raise _invalid(unknown[0])
    return {"ids": body.get("ids")}


def _public_base_url(request: Request) -> str:
    """The origin of a `downloadLink`, which the client calls with its
    key: PUBLIC_BASE_URL. Only on a local host (development, tests) may
    it be empty; the request's own base URL is then used. Anywhere else
    an empty setting is 503 UNAVAILABLE, logged at error level, before
    upstream is called."""
    if settings.PUBLIC_BASE_URL:
        return settings.PUBLIC_BASE_URL.rstrip("/")
    base_url = request.base_url
    if base_url.hostname in LOCAL_HOSTS:
        return str(base_url).rstrip("/")
    logger.error(
        "INV MGR API: PUBLIC_BASE_URL is not set; set it to this "
        "gateway's public https origin to serve POST /products/sds"
    )
    raise unavailable()


def _public_download_link(link: object, base_url: str) -> str | None:
    """sdsadmin's relative `files/<token>/` as this API's absolute URL.
    Anything else is null: an unknown link is never published."""
    match = (
        UPSTREAM_FILE_LINK.fullmatch(link) if isinstance(link, str) else None
    )
    if match is None or not is_file_token(match["token"]):
        # Never the link itself: it holds a file token.
        logger.warning("INV MGR API: unexpected download_link shape")
        return None
    return f"{base_url}{router.prefix}/files/{match['token']}"


@router.post(
    "/products/sds",
    summary="SDS documents of library products",
    description=(
        "The SDS document of each library product id in `ids`, at most 200 "
        "ids per call, as an array in request order (repeats dropped). An "
        "archived product is returned. If any id is not a product the key's "
        "user can read, the answer is 404 `ID_NOT_FOUND` with those ids in "
        "`details.ids`, and no document.\n\n"
        "`sectionData` holds sections 2 to 16; section 1 is the top-level "
        "fields. `downloadLink` is a short-lived link to the PDF, valid "
        "only with the same key (send the key header). `sdsId` is an opaque "
        "token, different on every response; compare `pdfMd5` or "
        "`revisionDate` to see whether the SDS changed.\n\n" + HEAVY_LIMIT
    ),
    response_model=list[ProductSdsSchema],
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: {
            "model": InvMgrErrorSchema,
            "description": (
                "`IDS_MISSING` (no ids), `LIMIT_TOO_HIGH` (more than 200; "
                "`details.field`, `details.max`) or `INVALID_REQUEST` "
                "(`details.field`: `ids`, a field other than `ids`, or "
                "`body` when the body is over 64 KB). The body must be a "
                "JSON object."
            ),
        },
        **NOT_FOUND_RESPONSE,
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": ProductSdsBodySchema.schema(),
                    "example": {"ids": [5501, 5502]},
                }
            },
        }
    },
)
@limiter.limit("5/minute")
async def products_sds(
    request: Request,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    body = _sds_batch_body(await _read_body(request))
    base_url = _public_base_url(request)
    documents = await client.post("products/sds/", json=body)
    if not isinstance(documents, list):
        documents = [documents]
    for document in documents:
        if isinstance(document, dict):
            document["download_link"] = _public_download_link(
                document.get("download_link"), base_url
            )
    return [_answer(ProductSdsSchema, document) for document in documents]


def is_file_token(token: str) -> bool:
    """sdsadmin's token pattern. A token of dots only is refused too: it
    would read as `.` or `..` in the upstream path."""
    return bool(FILE_TOKEN.fullmatch(token)) and bool(token.strip("."))


@router.get(
    "/files/{token}",
    summary="The PDF behind a downloadLink",
    description=(
        "The SDS PDF of a `downloadLink` from `POST /products/sds`. Send the "
        "same key the link was made for. The link expires; an expired, "
        "changed or foreign link, or a product the user can no longer read, "
        "is 404 `ID_NOT_FOUND`. Fetch the document again for a new "
        "link.\n\n" + NO_QUERY_RULE
    ),
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "The PDF, with `Content-Disposition`.",
            "content": {
                "application/pdf": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        },
        **INV_MGR_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
@limiter.limit("5/minute")
async def download_file(
    request: Request,
    token: str,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    if not is_file_token(token):
        raise InvMgrAPIError(status.HTTP_404_NOT_FOUND, ID_NOT_FOUND)
    upstream = await client.open_stream(f"files/{token}/")
    headers = {
        name: upstream.headers[name]
        for name in FILE_HEADERS
        if name in upstream.headers
    }
    return UpstreamFileResponse(upstream, headers)


# -- writes (slice 3a) -------------------------------------------------

# A path id: digits only, at most 19 (sdsadmin's route takes no more).
# Anything else is 404 ID_NOT_FOUND here, so only an integer is ever put
# into an upstream path.
PATH_ID = re.compile(r"[0-9]{1,19}")

PRODUCT_CONFLICT_DESCRIPTIONS = {
    PLAN_LIMIT_REACHED: "`PLAN_LIMIT_REACHED`: no free slot in the plan",
    ALREADY_IN_LOCATION: (
        "`ALREADY_IN_LOCATION`: the location already holds an active "
        "product with this SDS"
    ),
    PRODUCT_ARCHIVED: "`PRODUCT_ARCHIVED`: restore the product first",
}


def _conflict_response(*messages: str) -> dict:
    lines = "; ".join(PRODUCT_CONFLICT_DESCRIPTIONS[m] for m in messages)
    return {409: _error(lines + ".")}


WRITE_BAD_REQUEST = (
    "`INVALID_REQUEST`, with `details.field`: the body field that is "
    "wrong or unknown (`body` when the body is not a JSON object or is "
    "over 64 KB)."
)
WRITE_RULES = (
    "The key's user must also have this right in the Inventory Manager "
    "app; a scope never widens what the user may do (403 `FORBIDDEN`). An "
    "id the user cannot read is 404 `ID_NOT_FOUND`."
)


def _path_id(raw: str) -> int:
    if not PATH_ID.fullmatch(raw):
        raise InvMgrAPIError(status.HTTP_404_NOT_FOUND, ID_NOT_FOUND)
    return int(raw)


def _invalid(
    field: str | None = None, row: int | None = None
) -> InvMgrAPIError:
    details: dict = {"field": field} if field else {}
    if row is not None:
        details["row"] = row
    return InvMgrAPIError(
        status.HTTP_400_BAD_REQUEST, INVALID_REQUEST, details
    )


def _json_object(raw: bytes) -> dict:
    """The JSON object of a write body; an empty body is `{}`. Malformed
    JSON is 400 INVALID_REQUEST with no field, anything but an object
    names `body`."""
    if not raw.strip():
        return {}
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise _invalid()
    if not isinstance(body, dict):
        raise _invalid("body")
    return body


def _refuse_unknown(body: dict, schema: type[InvMgrBodySchema]) -> None:
    """400 INVALID_REQUEST naming the first unknown field (alphabetically,
    as sdsadmin)."""
    known = {field.alias for field in schema.__fields__.values()}
    unknown = sorted(set(body) - known)
    if unknown:
        raise _invalid(unknown[0])


def _write_body(raw: bytes, schema: type[InvMgrBodySchema]) -> dict:
    """The upstream body of a write: only the fields the caller sent
    (`{"parentId": null}` is sent as `{"parent_id": null}`; an absent
    field is not sent), under sdsadmin's names. Checked in sdsadmin's
    order: an empty body is `{}`; then an unknown field (first
    alphabetically), a missing field, a wrong type. Each is 400
    INVALID_REQUEST naming the field as sent, with no upstream call."""
    body = _json_object(raw)
    _refuse_unknown(body, schema)
    try:
        parsed = schema.parse_obj(body)
    except ValidationError as error:
        raise _invalid(str(error.errors()[0]["loc"][0]))
    return parsed.dict(exclude_unset=True)


OK = frozenset({status.HTTP_200_OK})
CREATED = frozenset({status.HTTP_201_CREATED})
OK_OR_CREATED = OK | CREATED
ACCEPTED = frozenset({status.HTTP_202_ACCEPTED})


async def _write(
    response: Response,
    client: InvMgrAPIClient,
    method: str,
    path: str,
    upstream_body: dict | None,
    answer: type[InvMgrSchema],
    success: frozenset[int],
    sent: dict[int, object],
    repeatable: bool = True,
    content: bytes | None = None,
):
    """Forwards one write and answers the upstream object through the
    public schema, with the upstream status: one of `success`, the
    route's documented statuses (201 on a create). An upstream 404 names
    only ids in `sent` (see `_public_ids`). `repeatable=False` on a write
    a second call would do twice: an answer lost after the request was
    sent is then 504 UPSTREAM_TIMEOUT (outcome unknown), not 503
    UNAVAILABLE. `content`, when given, is sent instead of
    `upstream_body` (the same body, already encoded)."""
    try:
        status_code, body = await client.write(
            method,
            path,
            json=None if content is not None else upstream_body,
            success=success,
            repeatable=repeatable,
            content=content,
        )
    except InvMgrAPIError as error:
        _public_ids(error, sent)
        raise
    response.status_code = status_code
    return _answer(answer, body)


def _inline_definitions(schema: dict) -> dict:
    """A pydantic schema with its nested models put in place: its
    `#/definitions/...` references do not resolve inside an OpenAPI
    document. Works on a copy: pydantic caches the schema."""
    schema = copy.deepcopy(schema)
    definitions = schema.pop("definitions", {})

    def inline(node):
        if isinstance(node, dict):
            ref = node.get("$ref", "")
            if ref.startswith("#/definitions/"):
                return inline(dict(definitions[ref.rsplit("/", 1)[1]]))
            return {key: inline(value) for key, value in node.items()}
        if isinstance(node, list):
            return [inline(value) for value in node]
        return node

    return inline(schema)


def _body_doc(schema: type[InvMgrBodySchema], example: dict) -> dict:
    return {
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": _inline_definitions(schema.schema()),
                    "example": example,
                }
            },
        }
    }


NO_BODY_DOC = {
    "requestBody": {
        "required": False,
        "content": {
            "application/json": {
                "schema": EmptyBodySchema.schema(),
                "example": {},
            }
        },
    }
}

LOCATION_ID = Path(..., alias="id", description="Location id.")
PRODUCT_ID = Path(..., alias="id", description="Library product id.")


@router.post(
    "/locations",
    summary="Create a location",
    description=(
        "Creates a location under `parentId` (null or absent: a root "
        "location) and answers it, 201, in the `GET /locations` item "
        "shape. Scope `location:write`. A location with the same name "
        "under the same parent is 400 `INVALID_REQUEST` (`details.field` "
        "= `name`); a hierarchy too deep, or a parent the user may not "
        "create under, is 400 `INVALID_REQUEST` (`parentId`) or 403 "
        "`FORBIDDEN`.\n\n" + WRITE_RULES
    ),
    status_code=status.HTTP_201_CREATED,
    response_model=LocationSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(WRITE_BAD_REQUEST),
        **NOT_FOUND_RESPONSE,
    },
    openapi_extra=_body_doc(
        LocationCreateBodySchema, {"name": "Room 2", "parentId": 7}
    ),
)
@limiter.limit("5/minute")
async def create_location(
    request: Request,
    response: Response,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    body = _write_body(await _read_body(request), LocationCreateBodySchema)
    return await _write(
        response,
        client,
        "POST",
        "locations/",
        body,
        LocationSchema,
        CREATED,
        _sent_ids(*_location_ids(body)),
    )


@router.patch(
    "/locations/{id}",
    summary="Rename, describe or move a location",
    description=(
        "Changes the fields sent, at least one, and answers the location. "
        "Scope `location:write`, and the key's user must be Owner, Admin "
        "or Admin with approval in that location. `parentId: null` makes "
        "it a root location; a field left out is not changed. Moving a "
        "location moves everything under it, so every location under it "
        "must be one the user can access (else 403 `FORBIDDEN`). A new "
        "parent that is the location itself or one under it, or a "
        "hierarchy too deep, is 400 `INVALID_REQUEST` (`parentId`). "
        "Values equal to the current ones answer 200 and change "
        "nothing.\n\n" + WRITE_RULES
    ),
    response_model=LocationSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(WRITE_BAD_REQUEST + " An empty body is `body`."),
        **NOT_FOUND_RESPONSE,
    },
    openapi_extra=_body_doc(
        LocationUpdateBodySchema, {"name": "Room 2B", "parentId": None}
    ),
)
@limiter.limit("5/minute")
async def update_location(
    request: Request,
    response: Response,
    location_id: QueryInt = LOCATION_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(location_id)
    body = _write_body(await _read_body(request), LocationUpdateBodySchema)
    return await _write(
        response,
        client,
        "PATCH",
        f"locations/{pk}/",
        body,
        LocationSchema,
        OK,
        _sent_ids((pk, pk), *_location_ids(body)),
    )


@router.patch(
    "/products/{id}",
    summary="Edit a library product",
    description=(
        "Changes the fields sent, at least one, and answers the product in "
        "the `GET /products` item shape. Scope `product:write`, and the "
        "key's user must be allowed to edit SDSs in the product's "
        'location. `""` clears a field (not `productName`).\n\n'
        "`ean` and `upc` are writable only when the product's SDS is the "
        "company's own private SDS. On an SDS from the shared database "
        "they are read-only: sending either is 400 `INVALID_REQUEST` with "
        "`details.field` = `ean` (or `upc` when only that was sent) and "
        "`details.reason` = `shared_sds`, and nothing is changed, not even "
        "the other fields sent.\n\n"
        "`chemicalNameSynonyms` and "
        "`externalSystemUrl` are saved but not in the item shape. Values "
        "equal to the current ones answer 200 and change nothing. When the "
        "company requires External System Id / Url, clearing one is 400 "
        "`INVALID_REQUEST`.\n\n" + WRITE_RULES
    ),
    response_model=ProductListItemSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(
            WRITE_BAD_REQUEST + " An empty body is `body`. `ean` / `upc` "
            "on a product whose SDS is shared: `details.reason` "
            "`shared_sds`."
        ),
        **NOT_FOUND_RESPONSE,
        **_conflict_response(PRODUCT_ARCHIVED),
    },
    openapi_extra=_body_doc(
        ProductUpdateBodySchema,
        {"productName": "Acetone 99%", "sku": "SKU-1", "externalSystemId": ""},
    ),
)
@limiter.limit("5/minute")
async def update_product(
    request: Request,
    response: Response,
    product_id: QueryInt = PRODUCT_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(product_id)
    body = _write_body(await _read_body(request), ProductUpdateBodySchema)
    return await _write(
        response,
        client,
        "PATCH",
        f"products/{pk}/",
        body,
        ProductListItemSchema,
        OK,
        _sent_ids((pk, pk)),
    )


@router.post(
    "/products/{id}/move",
    summary="Move a product to another location",
    description=(
        "Moves the product to `locationId` and answers it (its "
        "`locationId` is the destination). Scope `product:write`; the "
        "key's user must be allowed to move SDSs in the product's location "
        "and to add SDSs in the destination. Moving to the location it is "
        "in answers 200 and changes nothing.\n\n" + WRITE_RULES
    ),
    response_model=ProductListItemSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(WRITE_BAD_REQUEST),
        **NOT_FOUND_RESPONSE,
        **_conflict_response(ALREADY_IN_LOCATION, PRODUCT_ARCHIVED),
    },
    openapi_extra=_body_doc(ProductLocationBodySchema, {"locationId": 14}),
)
@limiter.limit("5/minute")
async def move_product(
    request: Request,
    response: Response,
    product_id: QueryInt = PRODUCT_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(product_id)
    body = _write_body(await _read_body(request), ProductLocationBodySchema)
    return await _write(
        response,
        client,
        "POST",
        f"products/{pk}/move/",
        body,
        ProductListItemSchema,
        OK,
        _sent_ids((pk, pk), *_location_ids(body)),
    )


@router.post(
    "/products/{id}/copy",
    summary="Copy a product to another location",
    description=(
        "Adds a copy of the product to `locationId` and answers the new "
        "product, 201 (amount cleared). Scope `product:write`; the same "
        "rights as a move. A copy uses a slot in the plan: 409 "
        "`PLAN_LIMIT_REACHED` when none is free. A copy into a location "
        "with an approval flow waits for approval, and `GET /products` "
        "does not list it until then. 503 `UNAVAILABLE` with "
        "`Retry-After` when another SDS is being added for the company at "
        "the same moment.\n\n" + WRITE_RULES
    ),
    status_code=status.HTTP_201_CREATED,
    response_model=ProductListItemSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(WRITE_BAD_REQUEST),
        **NOT_FOUND_RESPONSE,
        **_conflict_response(
            PLAN_LIMIT_REACHED, ALREADY_IN_LOCATION, PRODUCT_ARCHIVED
        ),
    },
    openapi_extra=_body_doc(ProductLocationBodySchema, {"locationId": 14}),
)
@limiter.limit("5/minute")
async def copy_product(
    request: Request,
    response: Response,
    product_id: QueryInt = PRODUCT_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(product_id)
    body = _write_body(await _read_body(request), ProductLocationBodySchema)
    return await _write(
        response,
        client,
        "POST",
        f"products/{pk}/copy/",
        body,
        ProductListItemSchema,
        CREATED,
        _sent_ids((pk, pk), *_location_ids(body)),
    )


@router.post(
    "/products/{id}/archive",
    summary="Archive a product",
    description=(
        "Archives the product and answers it (`isArchived: true`). No "
        "body, or `{}`. Scope `product:write`; the key's user must be "
        "allowed to archive SDSs in the product's location. Archiving an "
        "archived product answers 200 and changes nothing.\n\n" + WRITE_RULES
    ),
    response_model=ProductListItemSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(WRITE_BAD_REQUEST),
        **NOT_FOUND_RESPONSE,
    },
    openapi_extra=NO_BODY_DOC,
)
@limiter.limit("5/minute")
async def archive_product(
    request: Request,
    response: Response,
    product_id: QueryInt = PRODUCT_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(product_id)
    _write_body(await _read_body(request), EmptyBodySchema)
    return await _write(
        response,
        client,
        "POST",
        f"products/{pk}/archive/",
        None,
        ProductListItemSchema,
        OK,
        _sent_ids((pk, pk)),
    )


@router.post(
    "/products/{id}/restore",
    summary="Restore an archived product",
    description=(
        "Restores the product and answers it (`isArchived: false`). No "
        "body, or `{}`. Scope `product:write`; the key's user must be "
        "allowed to archive SDSs in the product's location. Restoring an "
        "active product answers 200 and changes nothing. A restore uses a "
        "slot in the plan: 409 `PLAN_LIMIT_REACHED` when none is free. "
        "503 `UNAVAILABLE` with `Retry-After` when another SDS is being "
        "added for the company at the same moment.\n\n" + WRITE_RULES
    ),
    response_model=ProductListItemSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(WRITE_BAD_REQUEST),
        **NOT_FOUND_RESPONSE,
        **_conflict_response(PLAN_LIMIT_REACHED, ALREADY_IN_LOCATION),
    },
    openapi_extra=NO_BODY_DOC,
)
@limiter.limit("5/minute")
async def restore_product(
    request: Request,
    response: Response,
    product_id: QueryInt = PRODUCT_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(product_id)
    _write_body(await _read_body(request), EmptyBodySchema)
    return await _write(
        response,
        client,
        "POST",
        f"products/{pk}/restore/",
        None,
        ProductListItemSchema,
        OK,
        _sent_ids((pk, pk)),
    )


# -- add by SDS id, use or dismiss the newer SDS (slice 3b, part 1) -----


def _upstream_sds_id(token: str, field: str) -> int:
    """The integer behind an opaque SDS id from the body. One that is not
    a token of this API (bad, foreign, a plain number) is 400
    INVALID_REQUEST naming the public field, with no upstream call."""
    try:
        return int(SdsIdInput.validate(token))
    except InvMgrAPIError:
        raise _invalid(field)


def _public_ids(error: InvMgrAPIError, sent: dict[int, object]) -> None:
    """Rewrites `details.ids` of an upstream 404 to the values the client
    sent: `sent` maps each integer the gateway put in the request to its
    public form (the client's own opaque token for an SDS id). An integer
    the gateway did not send is dropped, and so is one that stands for two
    sent values (an SDS id equal to the location id), so a raw SDS integer
    never reaches the client."""
    if error.status_code != status.HTTP_404_NOT_FOUND:
        return
    ids = error.details.get("ids")
    if not isinstance(ids, list):
        return
    public = [
        sent[value] for value in ids if type(value) is int and value in sent
    ]
    error.details = {"ids": public} if public else {}


def _sent_ids(*pairs: tuple[int, object]) -> dict[int, object]:
    """{integer sent upstream: its public form}, without the integers
    that stand for more than one value."""
    sent: dict[int, object] = {}
    ambiguous = set()
    for value, public in pairs:
        if value in sent and sent[value] != public:
            ambiguous.add(value)
        sent[value] = public
    return {k: v for k, v in sent.items() if k not in ambiguous}


def _location_ids(body: dict) -> list[tuple[int, object]]:
    """The location ids of a write body (`location_id`, `parent_id`), as
    `_sent_ids` pairs: the integer is what the client sent."""
    return [
        (body[name], body[name])
        for name in ("location_id", "parent_id")
        if isinstance(body.get(name), int)
    ]


async def _write_with_ids(
    response: Response,
    client: InvMgrAPIClient,
    path: str,
    upstream_body: dict,
    success: frozenset[int],
    sent: dict[int, object],
):
    return await _write(
        response,
        client,
        "POST",
        path,
        upstream_body,
        ProductListItemSchema,
        success,
        sent,
    )


ADD_CONFLICTS = _error(
    "`QUOTA_EXCEEDED`: the 30-day add quota shared with the MCP API is "
    "used up; `details.resetsAt` is when the next add is possible (ISO "
    "8601 UTC), or null when the quota is 0. `PLAN_LIMIT_REACHED`: no "
    "free slot in the plan. `ALREADY_IN_LOCATION`: the location holds "
    "only an archived product with this SDS (restore that one), or holds "
    "it in a product the key's user cannot see (waiting for approval, "
    "added by someone else)."
)
NEWER_CONFLICTS = (
    "`CANDIDATE_CHANGED`: `newerSdsId` is not the product's newer SDS now "
    "(it changed, was dismissed or used); `details.newerSdsId` is the "
    "current one as an opaque id, or null when there is none. Nothing was "
    "changed."
)
NEWER_RULES = (
    "Scope `product:write`. The company's plan must include newer-version "
    "data (else 403 `PLAN_REQUIRED`), and the key's user must be Owner, "
    "Admin or Admin with approval in the product's location (else 403 "
    "`FORBIDDEN`). Send the `newerSdsId` you read for this product from "
    "`GET /products` (`hasNewerVersion=true` lists them): any other value, "
    "or a product with no newer SDS now, is 409 `CANDIDATE_CHANGED` with "
    "the current one, and nothing changes. A repeat of a call that worked "
    "is 409 too. An id the user cannot read is 404 `ID_NOT_FOUND`."
)


@router.post(
    "/products/by-sds-id",
    summary="Add an SDS to a location",
    description=(
        "Adds the SDS `sdsId` (an opaque id from this API) to the location "
        "`locationId` and answers the product in the `GET /products` item "
        "shape: **201** with the new product, or **200** with the existing "
        "one when the location already holds an active product with this "
        "SDS (nothing is written and nothing is counted, so a repeat is "
        "safe). Scope `product:write`; the key's user must also be allowed "
        "to add SDSs in that location in the Inventory Manager app (else "
        "403 `FORBIDDEN`).\n\n"
        "A new SDS counts on the company's 30-day add quota, shared with "
        "the MCP API: when it is used up the answer is 409 "
        "`QUOTA_EXCEEDED` with `details.resetsAt`. An SDS the company "
        "already holds in another location is added without counting "
        "again. Each new product uses a slot in the plan: 409 "
        "`PLAN_LIMIT_REACHED` when none is free. A location that holds "
        "only an archived product with this SDS is 409 "
        "`ALREADY_IN_LOCATION`: restore that product instead. So is a "
        "location that holds the SDS in a product the key's user cannot "
        "see (waiting for approval, added by someone else); a product "
        "waiting for approval that this user added is the 200 answer. An "
        "SDS or "
        "location the user cannot see is 404 `ID_NOT_FOUND`, with the "
        "value you sent in `details.ids`. 503 `UNAVAILABLE` with "
        "`Retry-After` when another SDS is being added for the company at "
        "the same moment."
    ),
    status_code=status.HTTP_201_CREATED,
    response_model=ProductListItemSchema,
    responses={
        200: {
            "model": ProductListItemSchema,
            "description": (
                "The location already holds this SDS: the existing "
                "product. Nothing was written or counted."
            ),
        },
        201: {"description": "The new product."},
        **INV_MGR_ERROR_RESPONSES,
        400: _error(WRITE_BAD_REQUEST),
        **NOT_FOUND_RESPONSE,
        409: ADD_CONFLICTS,
    },
    openapi_extra=_body_doc(
        ProductBySdsIdBodySchema,
        {"sdsId": EXAMPLE_SDS_ID, "locationId": 12},
    ),
)
@limiter.limit("5/minute")
async def add_product_by_sds_id(
    request: Request,
    response: Response,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    body = _write_body(await _read_body(request), ProductBySdsIdBodySchema)
    token, location_id = body["sds_id"], body["location_id"]
    sds_id = _upstream_sds_id(token, "sdsId")
    return await _write_with_ids(
        response,
        client,
        "products/by-sds-id/",
        {"sds_id": sds_id, "location_id": location_id},
        OK_OR_CREATED,
        _sent_ids((sds_id, token), (location_id, location_id)),
    )


@router.post(
    "/products/{id}/use-newer-sds",
    summary="Switch a product to its newer SDS",
    description=(
        "Puts the newer SDS `newerSdsId` in place of the product's SDS and "
        "answers the product that now carries it, 200. That product has a "
        "**new `id`**: the old product is archived (`GET /products` with "
        "`includeArchived=true` still lists it). If the location already "
        "holds an active product with the newer SDS, that one is the "
        "answer. The product's edited name, attachments and labels are "
        "not copied. When the product is on the company's own private SDS "
        "and the newer SDS is a shared one, `ean` and `upc` are not "
        "copied either (null on the answer): they stay on the archived "
        "product. Not counted on the add quota. An archived product "
        "is 409 `PRODUCT_ARCHIVED`.\n\n" + NEWER_RULES
    ),
    response_model=ProductListItemSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(WRITE_BAD_REQUEST),
        **NOT_FOUND_RESPONSE,
        409: _error(
            NEWER_CONFLICTS + " `PRODUCT_ARCHIVED`: the product is archived."
        ),
    },
    openapi_extra=_body_doc(
        NewerSdsBodySchema, {"newerSdsId": EXAMPLE_SDS_ID}
    ),
)
@limiter.limit("5/minute")
async def use_newer_sds(
    request: Request,
    response: Response,
    product_id: QueryInt = PRODUCT_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(product_id)
    body = _write_body(await _read_body(request), NewerSdsBodySchema)
    newer_sds_id = _upstream_sds_id(body["newer_sds_id"], "newerSdsId")
    return await _write_with_ids(
        response,
        client,
        f"products/{pk}/use-newer-sds/",
        {"newer_sds_id": newer_sds_id},
        OK,
        # The SDS id as the client's own token, as on by-sds-id: an SDS
        # integer equal to the product id is dropped, never echoed.
        _sent_ids((pk, pk), (newer_sds_id, body["newer_sds_id"])),
    )


@router.post(
    "/products/{id}/dismiss-newer-sds",
    summary="Keep the current SDS and dismiss the newer one",
    description=(
        "Records that the company keeps the product's current SDS and "
        "does not want the newer SDS `newerSdsId`, and answers the same "
        "product, 200 (`hasNewerVersion: false`, `newerSdsId: null`). The "
        "dismissal is for the company and that SDS: **every copy of this "
        "SDS in the company's library** stops offering the newer SDS, also "
        "in locations the key's user cannot see. The body takes only "
        "`newerSdsId` (no reason). An archived product can be "
        "dismissed.\n\n" + NEWER_RULES
    ),
    response_model=ProductListItemSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(WRITE_BAD_REQUEST),
        **NOT_FOUND_RESPONSE,
        409: _error(NEWER_CONFLICTS),
    },
    openapi_extra=_body_doc(
        NewerSdsBodySchema, {"newerSdsId": EXAMPLE_SDS_ID}
    ),
)
@limiter.limit("5/minute")
async def dismiss_newer_sds(
    request: Request,
    response: Response,
    product_id: QueryInt = PRODUCT_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(product_id)
    body = _write_body(await _read_body(request), NewerSdsBodySchema)
    newer_sds_id = _upstream_sds_id(body["newer_sds_id"], "newerSdsId")
    return await _write_with_ids(
        response,
        client,
        f"products/{pk}/dismiss-newer-sds/",
        {"newer_sds_id": newer_sds_id},
        OK,
        # The SDS id as the client's own token, as on by-sds-id: an SDS
        # integer equal to the product id is dropped, never echoed.
        _sent_ids((pk, pk), (newer_sds_id, body["newer_sds_id"])),
    )


# -- add by URL or PDF, upload status (slice 3b, part 2) ----------------

# An upload id: a UUID in its 8-4-4-4-12 hex form. Anything else is 404
# ID_NOT_FOUND here, and only the canonical form goes into the path.
UPLOAD_ID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{12}"
)
# The name the PDF travels under: the client's file name is never sent
# (sdsadmin keeps it only on the app's import record, never in an
# answer of this API).
UPLOAD_FILENAME = "SDS.pdf"

UPLOAD_RULES = (
    "Scope `product:write`. The key's user must be Owner, Admin or Admin "
    "with approval in the location and allowed to add SDSs there in the "
    "Inventory Manager app (else 403 `FORBIDDEN`). A location the user "
    "cannot see is 404 `ID_NOT_FOUND`.\n\n"
    "**Asynchronous.** The answer is 202 with an upload status "
    "(`status: processing`) before the product exists: SDS Manager "
    "extracts the PDF first. Poll `GET /products/uploads/{uploadId}` "
    "until `status` is `succeeded` (the product is in `product`) or "
    "`failed` (`reason`). A status is kept for one hour after its last "
    "change, then that call is 404.\n\n"
    "**Quota.** A new SDS counts on the company's 30-day add quota, "
    "shared with the MCP API; an SDS the company's library already "
    "holds does not count. When the quota or the plan is full the add is "
    "refused up front (409 `QUOTA_EXCEEDED` with `details.resetsAt`, or "
    "409 `PLAN_LIMIT_REACHED`); if it fills while the PDF is extracted, "
    "the upload ends `failed` with `reason` `quota_exceeded` or "
    "`plan_limit_reached`.\n\n"
    "**Repeats.** There is no idempotency key: a retried upload is a new "
    "upload with a new `uploadId`. It ends `succeeded` with "
    "`alreadyInLocation: true` and the existing product, and is not "
    "counted again.\n\n"
    "**SDS requests.** An upload never fills an existing SDS request by "
    "file name: the product is created in the target location (or the "
    "upload ends `alreadyInLocation`).\n\n"
    "**`busy`.** `failed` with `reason` `busy` is rare; add the file "
    "again.\n\n"
    "**File.** One PDF, at most 25 MB and 200 pages. A refused file is "
    "400 `INVALID_REQUEST` with `details.field` and `details.reason` "
    "(`not_a_pdf`, `too_large`, `too_many_pages`).\n\n" + HEAVY_LIMIT
)
UPLOAD_CONFLICTS = _error(
    "`QUOTA_EXCEEDED`: the 30-day add quota shared with the MCP API is "
    "used up; `details.resetsAt` is when the next add is possible (ISO "
    "8601 UTC), or null when the quota is 0. `PLAN_LIMIT_REACHED`: no "
    "free slot in the plan. Nothing was fetched or stored."
)
UPLOAD_STATUS_DOC = (
    "The upload status: `uploadId` to poll, `status: processing`, "
    "`progress: 0`."
)


def _upload_bad_request(fields: str, reasons: str) -> dict:
    return _error(
        "`INVALID_REQUEST`, with `details.field` "
        f"({fields}) and, when the {reasons}. Nothing was stored."
    )


@router.post(
    "/products/by-url",
    summary="Add an SDS from a PDF URL",
    description=(
        "Fetches the PDF at `url` and adds it to the location "
        "`locationId`. SDS Manager fetches the URL while the call waits "
        "(up to 100 seconds); the gateway never opens it. Only http and "
        "https URLs of public addresses are fetched (else 400, "
        "`details.reason` `url_not_allowed`). A site that does not answer "
        "in time is 504 `UPSTREAM_TIMEOUT`: nothing was added, retry "
        "later. Any other failed fetch is 400 with `details.reason` "
        "`fetch_failed`.\n\n" + UPLOAD_RULES
    ),
    status_code=status.HTTP_202_ACCEPTED,
    response_model=UploadStatusSchema,
    responses={
        202: {"description": UPLOAD_STATUS_DOC},
        **INV_MGR_ERROR_RESPONSES,
        400: _upload_bad_request(
            "`url`, `locationId`, an unknown field, or `body` when the body "
            "is not a JSON object or is over 64 KB",
            "URL or its file is refused, `details.reason`: "
            "`url_not_allowed`, `fetch_failed`, `not_a_pdf`, `too_large` or "
            "`too_many_pages`",
        ),
        **NOT_FOUND_RESPONSE,
        409: UPLOAD_CONFLICTS,
        504: _error(
            f"`{UPSTREAM_TIMEOUT}`: the URL did not answer in time. "
            "Nothing was added; retry later."
        ),
    },
    openapi_extra=_body_doc(
        ProductByUrlBodySchema,
        {
            "url": "https://www.example.com/sds/acetone-en.pdf",
            "locationId": 12,
        },
    ),
)
@limiter.limit("5/minute")
async def add_product_by_url(
    request: Request,
    response: Response,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    body = _write_body(await _read_body(request), ProductByUrlBodySchema)
    location_id = body["location_id"]
    try:
        status_code, answer = await client.write(
            "POST",
            "products/by-url/",
            json={"url": body["url"], "location_id": location_id},
            timeout=settings.INV_MGR_BY_URL_TIMEOUT,
            success=ACCEPTED,
        )
    except InvMgrAPIError as error:
        _public_ids(error, _sent_ids((location_id, location_id)))
        raise
    response.status_code = status_code
    return _answer(UploadStatusSchema, answer)


@router.post(
    "/products/by-pdf",
    summary="Add an SDS from a PDF file",
    description=(
        "Uploads one PDF (`multipart/form-data`: a `file` part and a "
        "`locationId` part, nothing else) and adds it to the location "
        "`locationId`. The file's own name and content type are not used. "
        "A body that is not `multipart/form-data`, a missing or repeated "
        "`file`, or any other part is 400 `INVALID_REQUEST` naming it in "
        "`details.field`. `Content-Type` takes only the `boundary` "
        "parameter; each part needs `Content-Disposition: form-data` with "
        "`name` (and `filename` on the file); nothing may follow the "
        "closing boundary but one line break. Otherwise the answer is 400 "
        "with `details.field` = `body`.\n\n" + UPLOAD_RULES
    ),
    status_code=status.HTTP_202_ACCEPTED,
    response_model=UploadStatusSchema,
    responses={
        202: {"description": UPLOAD_STATUS_DOC},
        **INV_MGR_ERROR_RESPONSES,
        400: _upload_bad_request(
            "`file`, `locationId`, an unknown part's name, or `body` when "
            "the body is not `multipart/form-data`",
            "file is refused, `details.reason`: `not_a_pdf`, `too_large` "
            "or `too_many_pages`",
        ),
        **NOT_FOUND_RESPONSE,
        409: UPLOAD_CONFLICTS,
        504: _error(
            f"`{UPSTREAM_TIMEOUT}`: the file was sent but its answer was "
            "lost, so the upload may have started. Look for the product "
            "in the location (`GET /products?locationId=`) before sending "
            "the file again; a repeat is a new upload."
        ),
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file", "locationId"],
                        "properties": {
                            "file": {
                                "type": "string",
                                "format": "binary",
                                "description": "One PDF, at most 25 MB and "
                                "200 pages.",
                            },
                            "locationId": {
                                "type": "integer",
                                "description": "The location to add the "
                                "SDS to.",
                                "example": 12,
                            },
                        },
                        "additionalProperties": False,
                    },
                    "encoding": {"file": {"contentType": "application/pdf"}},
                }
            },
        }
    },
)
@limiter.limit("5/minute")
async def add_product_by_pdf(
    request: Request,
    response: Response,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    # Read here, after the key check, never as a FastAPI form parameter:
    # first the headers, then (a key the failed-key guard has not seen
    # work is proven with one `GET me/` first, so a made-up key is
    # counted and limited) the body.
    boundary = pdf_upload_boundary(request)
    await client.prove_key()
    content, location_id = await read_pdf_upload(request, boundary)
    try:
        status_code, answer = await client.post_multipart(
            "products/by-pdf/",
            data={"location_id": str(location_id)},
            files={"file": (UPLOAD_FILENAME, content, "application/pdf")},
            success=ACCEPTED,
        )
    except InvMgrAPIError as error:
        if error.status_code == status.HTTP_413_REQUEST_ENTITY_TOO_LARGE:
            # An edge in front of sdsadmin refused the size.
            raise InvMgrAPIError(
                status.HTTP_400_BAD_REQUEST,
                INVALID_REQUEST,
                {"field": FILE_PART, "reason": TOO_LARGE},
            )
        _public_ids(error, _sent_ids((location_id, location_id)))
        raise
    response.status_code = status_code
    return _answer(UploadStatusSchema, answer)


@router.get(
    "/products/uploads/{uploadId}",
    summary="Status of an add by URL or PDF",
    description=(
        "How an upload from `POST /products/by-url` or `POST "
        "/products/by-pdf` is going. Poll until `status` is `succeeded` "
        "or `failed`; a few seconds apart is enough. Scope "
        "`product:write`. Only uploads the key's user made through this "
        "API (with any of the user's keys) are found. An unknown upload, "
        "another user's, or one whose status has expired (one hour after "
        "its last change) is 404 `ID_NOT_FOUND`.\n\n"
        "`reason` `busy` is rare: add the file again.\n\n" + NO_QUERY_RULE
    ),
    response_model=UploadStatusSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
@limiter.limit("5/minute")
async def upload_status(
    request: Request,
    upload_id: str = Path(
        ..., alias="uploadId", description="`uploadId` from the add."
    ),
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    if not UPLOAD_ID.fullmatch(upload_id):
        raise InvMgrAPIError(status.HTTP_404_NOT_FOUND, ID_NOT_FOUND)
    canonical = str(uuid.UUID(upload_id))
    try:
        answer = await client.get(f"products/uploads/{canonical}/")
    except InvMgrAPIError as error:
        if error.status_code == status.HTTP_404_NOT_FOUND:
            # sdsadmin names the canonical id: answer the one sent.
            error.details = {"ids": [upload_id]}
        raise
    return _answer(UploadStatusSchema, answer)


# -- global search (slice 3c) -------------------------------------------

# Public `orderBy` value -> sdsadmin's `order_by` value (it sorts
# descending). sdsadmin's values are search-index field names and stay
# internal; any other value is 400 here, with no upstream call.
SEARCH_ORDER_BY = {
    "revisionDate": "sds_pdf_revision_date",
    "productName": "sds_pdf_product_name",
}
SEARCH_ORDER_BY_QUERY = Query(
    None,
    alias="orderBy",
    description="Sort, descending, instead of by relevance.",
    enum=list(SEARCH_ORDER_BY),
)


@router.get(
    "/sds-search",
    summary="Search the global SDS database",
    description=(
        "Searches SDS Manager's shared database of SDSs for `search` and "
        "answers one list of candidates, at most 100, in relevance order "
        "(or `orderBy`, descending). Scope `global_search:read`.\n\n"
        "**Candidates only.** No document, no sections and no file: add "
        "a candidate to a location with `POST /products/by-sds-id` "
        "(`sdsId` from here), then read it from the library (`POST "
        "/products/sds`). Every candidate can be added.\n\n"
        "**One list, no paging.** There is no cursor, no total and no "
        "second page; narrow the query or the filters instead. Any other "
        "query parameter, or one sent twice, is 400 `INVALID_REQUEST` "
        "naming it, and is not counted.\n\n"
        "**Monthly search balance.** Every counted search takes one from "
        "the company's monthly balance, shared by all its keys; a new key "
        "does not add any. A search with no hits counts. The same query "
        "(extra spaces ignored) with the same filters again within 60 "
        "seconds of the first counted call is not counted again; the "
        "window does not move with later calls. The same query in a "
        "different letter case counts as a new search: some fields are "
        "matched case-sensitively. A refused call (400, 401, "
        "403) is not counted, and neither is a search that fails on our "
        "side (503). `GET /me` shows the balance (`globalSearchLimit`, "
        "`globalSearchRemaining`, `globalSearchResetsAt`). When it is "
        "spent the answer is 409 `SEARCH_QUOTA_EXCEEDED` with "
        "`details.resetsAt` (the first day of next month, UTC) and "
        "`details.limit`: do not "
        "retry before `resetsAt`. The balance is reset each month (UTC) "
        "and unused searches do not carry over.\n\n"
        "**Burst.** At most 30 searches a minute per company by default: "
        "429 `RATE_LIMITED` with `details.limit` = `search_minute` and "
        "`Retry-After`.\n\n"
        "To search your own library, use `GET /products?search=`: it is "
        "not counted and needs no `global_search:read`.\n\n"
        "`sdsId` is an opaque token, different on every response for the "
        "same SDS. Do not compare them."
    ),
    response_model=SdsSearchSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(
            "`INVALID_REQUEST`, with `details.field`: `search` when it is "
            "missing or holds no letter or digit, a filter whose value is "
            "unknown, or a query parameter that is not listed or is sent "
            "twice. Not counted."
        ),
        409: _error(
            f"`{SEARCH_QUOTA_EXCEEDED}`: the monthly search balance is "
            "spent. `details.resetsAt` (ISO 8601 UTC), `details.limit`. "
            "Do not retry before `resetsAt`."
        ),
        429: _error(
            "`RATE_LIMITED`, with `details.limit` (`search_minute` for the "
            "search burst) and a `Retry-After` header."
        ),
    },
)
@limiter.limit("5/minute")
async def sds_search(
    request: Request,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
    search: str = Query(
        ...,
        description=(
            "What to look for, e.g. a product name or product code. Must "
            "hold at least one letter or digit."
        ),
    ),
    language_code: str
    | None = Query(
        None,
        alias="languageCode",
        description="Only SDSs in this language (code, e.g. `en`).",
    ),
    region: str
    | None = Query(
        None,
        description="Only SDSs for this region (short name, e.g. `EU`).",
    ),
    minimum_year: QueryInt
    | None = Query(
        None,
        alias="minimumYear",
        description="Only SDSs revised in this year or later (four digits).",
    ),
    order_by: str | None = SEARCH_ORDER_BY_QUERY,
):
    if order_by is not None and order_by not in SEARCH_ORDER_BY:
        raise InvMgrAPIError(
            status.HTTP_400_BAD_REQUEST, INVALID_REQUEST, {"field": "orderBy"}
        )
    params = _present(
        {
            "search": search,
            "language_code": language_code,
            "region": region,
            "minimum_year": minimum_year,
            "order_by": SEARCH_ORDER_BY.get(order_by),
        }
    )
    return _answer(
        SdsSearchSchema, await client.get("sds-search/", params=params)
    )


# -- SDS requests and product lists (slice 4a) --------------------------

SDS_REQUEST_ID = Path(..., alias="id", description="SDS request id.")
PRODUCT_LIST_ID = Path(..., alias="id", description="Product list id.")
LIMIT_QUERY = Query(None, description="Page size, 1 to 200. Default 100.")
CURSOR_QUERY = Query(None, description="`nextCursor` from the previous page.")
SDS_REQUEST_ABOUT = (
    "An SDS request is a product the company has asked for that has no "
    "SDS yet: what was entered (name, supplier, product code, language), "
    "never SDS data. Scope `product_list:read`. Only open requests in "
    "locations the key's user can see are listed. Once an SDS is found "
    "for it, the request becomes a library product and is no longer "
    "here: read it with `GET /products`."
)
PRODUCT_LIST_ABOUT = (
    "A product list is one import of products into the library. Scope "
    "`product_list:read`; the key's user must also have the \"import "
    'product list" right in the Inventory Manager app (role and plan), '
    "else 403 `FORBIDDEN`. Rows in locations the key's user cannot see "
    "are not returned and not counted."
)
NOT_FOUND_ID = (
    "An id the key's user cannot see (another company's, outside the "
    "user's locations, or gone) is 404 `ID_NOT_FOUND` with the id in "
    "`details.ids`."
)


async def _list_page(
    client: InvMgrAPIClient,
    path: str,
    item: type[InvMgrSchema],
    params: dict,
    sent: dict[int, object],
):
    """A list page; an upstream 404 names only the ids in `sent` (what
    the client sent: the path id, the id filters)."""
    return _answer(
        InvMgrListSchema[item], await _filtered_get(client, path, params, sent)
    )


def _path_ids(pk: int) -> dict[int, object]:
    """The path id as the only id an upstream 404 may name."""
    return _sent_ids((pk, pk))


@router.get(
    "/sds-requests",
    summary="Open SDS requests",
    description=(
        SDS_REQUEST_ABOUT + "\n\n"
        "Sorted by `updatedAt`, then `id`, as `GET /products`; requests "
        "without `updatedAt` come last. For a delta sync, pass the newest "
        "`updatedAt` you have seen as `updatedAfter`.\n\n" + LIST_PAGING
    ),
    response_model=InvMgrListSchema[SdsRequestSchema],
    responses={
        **INV_MGR_ERROR_RESPONSES,
        **LIST_BAD_REQUEST_RESPONSE,
        **NOT_FOUND_RESPONSE,
    },
)
@limiter.limit("5/minute")
async def sds_requests(
    request: Request,
    location_id: QueryInt
    | None = Query(
        None,
        alias="locationId",
        description=(
            "Only this location, not its children. Unknown or not "
            "accessible: 404 `ID_NOT_FOUND`."
        ),
    ),
    status_filter: str
    | None = Query(
        None,
        alias="status",
        description=(
            "Only requests with this `status` (one value). A value that "
            "is not a known status is 400 `INVALID_REQUEST`."
        ),
    ),
    updated_after: str
    | None = Query(
        None,
        alias="updatedAfter",
        description=(
            "`YYYY-MM-DD` (midnight UTC) or an ISO-8601 datetime (no offset "
            "means UTC). Requests updated at or after this instant."
        ),
    ),
    cursor: str | None = CURSOR_QUERY,
    limit: QueryInt | None = LIMIT_QUERY,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    return await _list_page(
        client,
        "sds-requests/",
        SdsRequestSchema,
        {
            "location_id": location_id,
            "status": status_filter,
            "updated_after": updated_after,
            "cursor": cursor,
            "limit": limit,
        },
        _filter_ids(location_id),
    )


@router.get(
    "/sds-requests/{id}",
    summary="One open SDS request",
    description=(
        SDS_REQUEST_ABOUT + "\n\n" + NOT_FOUND_ID + " So is a request that "
        "is no longer open (an SDS was found, or it was archived or "
        "deleted).\n\n" + NO_QUERY_RULE
    ),
    response_model=SdsRequestSchema,
    responses={**INV_MGR_ERROR_RESPONSES, **NOT_FOUND_RESPONSE},
)
@limiter.limit("5/minute")
async def sds_request(
    request: Request,
    request_id: QueryInt = SDS_REQUEST_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(request_id)
    return _answer(
        SdsRequestSchema,
        await _filtered_get(client, f"sds-requests/{pk}/", {}, _path_ids(pk)),
    )


@router.get(
    "/product-lists",
    summary="Product lists",
    description=(
        PRODUCT_LIST_ABOUT + " The company's Owner sees every list; any "
        "other user the lists they started or that hold a row they can "
        "see.\n\nSorted by `id`. The counts are now, also while a list is "
        "`in_progress`.\n\n" + LIST_PAGING
    ),
    response_model=InvMgrListSchema[ProductListSchema],
    responses={**INV_MGR_ERROR_RESPONSES, **LIST_BAD_REQUEST_RESPONSE},
)
@limiter.limit("5/minute")
async def product_lists(
    request: Request,
    cursor: str | None = CURSOR_QUERY,
    limit: QueryInt | None = LIMIT_QUERY,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    return await _list_page(
        client,
        "product-lists/",
        ProductListSchema,
        {"cursor": cursor, "limit": limit},
        {},
    )


@router.get(
    "/product-lists/{id}",
    summary="One product list",
    description=(
        PRODUCT_LIST_ABOUT + "\n\n" + NOT_FOUND_ID + "\n\n" + NO_QUERY_RULE
    ),
    response_model=ProductListSchema,
    responses={**INV_MGR_ERROR_RESPONSES, **NOT_FOUND_RESPONSE},
)
@limiter.limit("5/minute")
async def product_list(
    request: Request,
    list_id: QueryInt = PRODUCT_LIST_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(list_id)
    return _answer(
        ProductListSchema,
        await _filtered_get(client, f"product-lists/{pk}/", {}, _path_ids(pk)),
    )


@router.get(
    "/product-lists/{id}/items",
    summary="Rows of a product list",
    description=(
        PRODUCT_LIST_ABOUT + "\n\n"
        "Each row is what was imported, its `state`, and what it is now: "
        "`productId` (use it with `POST /products/sds`, scope `sds:read`) "
        "or `sdsRequestId` (use it with `GET /sds-requests/{id}`). No SDS "
        "data. " + NOT_FOUND_ID + "\n\nSorted by `id`. " + LIST_PAGING
    ),
    response_model=InvMgrListSchema[ProductListRowSchema],
    responses={
        **INV_MGR_ERROR_RESPONSES,
        **LIST_BAD_REQUEST_RESPONSE,
        **NOT_FOUND_RESPONSE,
    },
)
@limiter.limit("5/minute")
async def product_list_rows(
    request: Request,
    list_id: QueryInt = PRODUCT_LIST_ID,
    cursor: str | None = CURSOR_QUERY,
    limit: QueryInt | None = LIMIT_QUERY,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(list_id)
    return await _list_page(
        client,
        f"product-lists/{pk}/items/",
        ProductListRowSchema,
        {"cursor": cursor, "limit": limit},
        _path_ids(pk),
    )


# -- create and match SDS requests (slice 4b) ---------------------------

SDS_REQUEST_BAD_REQUEST = (
    WRITE_BAD_REQUEST + " A text field with `<` or `>` also has "
    "`details.reason` `html`."
)
SDS_REQUEST_CREATE_CONFLICTS = _error(
    "`PLAN_LIMIT_REACHED`: the plan's limit on SDS requests is reached."
)
SDS_REQUEST_TIMEOUT = (
    "A 504 `UPSTREAM_TIMEOUT` means the gateway stopped waiting and the "
    "request may have been made: look for it with `GET /sds-requests` "
    "(`locationId`, and `updatedAfter` = the time you sent it) before "
    "sending it again."
)
SDS_REQUEST_MATCH_CONFLICTS = _error(
    "`SDS_REQUEST_NOT_OPEN`: the request is not open; `details.state` is "
    "`matched` (an SDS is linked already), `closed` (archived) or "
    "`pending` (an SDS was requested for it). A request waiting for "
    "approval is 404, as on `GET /sds-requests/{id}`. "
    "`ALREADY_IN_LOCATION`: the request's location already holds this SDS. "
    "`QUOTA_EXCEEDED`: the 30-day add quota shared with the MCP API is used "
    "up; `details.resetsAt` is when the next add is possible (ISO 8601 "
    "UTC), or null when the quota is 0. `PLAN_LIMIT_REACHED`: no free slot "
    "in the plan."
)


@router.post(
    "/sds-requests",
    summary="Create an SDS request",
    description=(
        "Files a request for the SDS of a product in the location "
        "`locationId` and answers it, **201**, in the "
        "`GET /sds-requests/{id}` shape. Scope `product_list:write`.\n\n"
        "Who may create: a user with access to the location. When the "
        "company does not let employees request SDSs, only a user with an "
        "admin role in the location (Owner, Admin or Admin with approval). "
        "Anyone else is 403 `FORBIDDEN`. A location the user cannot see is "
        "404 `ID_NOT_FOUND` with `locationId` in `details.ids`.\n\n"
        "The location's users who have the new-request notification "
        "switched on get one e-mail per request, exactly as for a request "
        "made in the Inventory Manager app. There is no duplicate check: "
        "the same request sent twice makes two requests. "
        + SDS_REQUEST_TIMEOUT
        + "\n\n"
        "`ean` and `upc` cannot be set here (unknown fields, 400). The "
        "text may not contain `<` or `>` (400 `INVALID_REQUEST`, "
        "`details.reason` `html`). The plan's limit on SDS requests is 409 "
        "`PLAN_LIMIT_REACHED`. Find an SDS for the request with "
        "`POST /sds-requests/{id}/match`."
    ),
    status_code=status.HTTP_201_CREATED,
    response_model=SdsRequestSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(SDS_REQUEST_BAD_REQUEST),
        **NOT_FOUND_RESPONSE,
        409: SDS_REQUEST_CREATE_CONFLICTS,
        504: _error(f"`{UPSTREAM_TIMEOUT}`. " + SDS_REQUEST_TIMEOUT),
    },
    openapi_extra=_body_doc(
        SdsRequestCreateBodySchema,
        {
            "locationId": 12,
            "productName": "Acetone",
            "supplier": "Acme Chemicals",
            "productCode": "A-100",
            "language": "no",
        },
    ),
)
@limiter.limit("5/minute")
async def create_sds_request(
    request: Request,
    response: Response,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    body = _write_body(await _read_body(request), SdsRequestCreateBodySchema)
    return await _write(
        response,
        client,
        "POST",
        "sds-requests/",
        body,
        SdsRequestSchema,
        CREATED,
        _sent_ids(*_location_ids(body)),
        # A second call makes a second request and e-mail.
        repeatable=False,
    )


@router.post(
    "/sds-requests/{id}/match",
    summary="Match an SDS request to an SDS",
    description=(
        "Links the SDS `sdsId` (an opaque id from this API, e.g. from "
        "`GET /sds-search`) to the open SDS request `{id}`, and answers "
        "200 `{sdsRequestId, sdsRequestStatus, product}`. The request "
        "**becomes the product, with the same id**: afterwards "
        "`GET /sds-requests/{id}` is 404 and the product is on "
        "`GET /products`. `product` is in the `GET /products` item shape. "
        "`useSdsData` (default true) gives the product the SDS's product "
        "name and supplier; false keeps the request's own.\n\n"
        "Needs both scopes `product_list:write` and `product:write`; the "
        "key's user must also be allowed to add SDSs in the request's "
        "location in the Inventory Manager app (else 403 `FORBIDDEN`).\n\n"
        "Counts on the company's 30-day add quota, shared with the MCP "
        "API, only when the SDS is new to the company's library: when it "
        "is used up the answer is 409 `QUOTA_EXCEEDED` with "
        "`details.resetsAt`. The product uses a slot in the plan: 409 "
        "`PLAN_LIMIT_REACHED` when none is free. 409 `ALREADY_IN_LOCATION` "
        "when the location already holds that SDS (also archived, or in a "
        "product the key's user cannot see); the request stays open. 409 "
        "`SDS_REQUEST_NOT_OPEN` with `details.state` (`matched`, `closed` "
        "or `pending`) when the request is not open, e.g. a repeat of a "
        "match that worked. A request or SDS the user cannot see is 404 "
        "`ID_NOT_FOUND`, with the value you sent in `details.ids`. 503 "
        "`UNAVAILABLE` with `Retry-After` when another SDS is being added "
        "for the company at the same moment."
    ),
    response_model=SdsRequestMatchSchema,
    responses={
        **INV_MGR_ERROR_RESPONSES,
        400: _error(WRITE_BAD_REQUEST),
        **NOT_FOUND_RESPONSE,
        409: SDS_REQUEST_MATCH_CONFLICTS,
    },
    openapi_extra=_body_doc(
        SdsRequestMatchBodySchema,
        {"sdsId": EXAMPLE_SDS_ID, "useSdsData": True},
    ),
)
@limiter.limit("5/minute")
async def match_sds_request(
    request: Request,
    response: Response,
    request_id: QueryInt = SDS_REQUEST_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(request_id)
    body = _write_body(await _read_body(request), SdsRequestMatchBodySchema)
    token = body.pop("sds_id")
    sds_id = _upstream_sds_id(token, "sdsId")
    return await _write(
        response,
        client,
        "POST",
        f"sds-requests/{pk}/match/",
        {"sds_id": sds_id, **body},
        SdsRequestMatchSchema,
        OK,
        # The SDS id as the client's own token, as on by-sds-id: an SDS
        # integer equal to the request id is dropped, never echoed.
        _sent_ids((pk, pk), (sds_id, token)),
    )


# -- restricted-list hits and the audit log (slice 4c) ------------------

HEAVY_READ_ERROR_RESPONSES = {
    **INV_MGR_ERROR_RESPONSES,
    **LIST_BAD_REQUEST_RESPONSE,
    **NOT_FOUND_RESPONSE,
    429: _error(
        "`RATE_LIMITED`, with `details.limit` (`heavy`: the limit all heavy "
        "routes share, 10 calls per 3 minutes per company by default) and a "
        "`Retry-After` header."
    ),
}
FILTER_NOT_FOUND = (
    "Unknown or not visible to the key's user: 404 `ID_NOT_FOUND` with the "
    "id in `details.ids`."
)


def _filter_ids(*values: str | None) -> dict[int, object]:
    """The id filters the client sent, as `_public_ids` pairs: an upstream
    404 may name only these. Read as sdsadmin reads them (`int()`); a value
    that is not an integer is sdsadmin's 400, never a 404."""
    pairs = []
    for value in values:
        if value is None:
            continue
        try:
            number = int(value)
        except ValueError:
            continue
        pairs.append((number, number))
    return _sent_ids(*pairs)


async def _filtered_get(
    client: InvMgrAPIClient, path: str, params: dict, sent: dict[int, object]
) -> object:
    try:
        return await client.get(path, params=_present(params))
    except InvMgrAPIError as error:
        _public_ids(error, sent)
        raise


@router.get(
    "/restricted-list-hits",
    summary="Products with ingredients on restricted lists",
    description=(
        "One row per regulated ingredient per product: a product in the "
        "key's user's locations whose SDS lists a substance on a "
        "regulation list the user follows. Scope `compliance:read`.\n\n"
        "**Which lists count.** The lists the key's user follows in the "
        "Inventory Manager app: their own selection of lists, or, when they "
        "have chosen none, the lists of their region or country plus the "
        "worldwide lists; and their selection of the company's own lists "
        "(`list.isPrivate` true). The selection is per user, so two users "
        "of one company can see different hits. A list the user does not "
        "follow gives no hit.\n\n"
        "Archived products are not included, nor products waiting for "
        "approval. `details` is the list's own text about the substance, "
        "or null; there is no separate numeric limit value. Sorted by "
        "product id, then the hits of each product in a fixed order. "
        "`totalCount` is counted when the first page is read and repeated "
        "on later pages.\n\n"
        "`product.sdsId` is an opaque token, different on every response "
        "for the same SDS.\n\n" + HEAVY_LIMIT + "\n\n" + LIST_PAGING
    ),
    response_model=InvMgrListSchema[RestrictedListHitSchema],
    responses=HEAVY_READ_ERROR_RESPONSES,
)
@limiter.limit("5/minute")
async def restricted_list_hits(
    request: Request,
    location_id: QueryInt
    | None = Query(
        None,
        alias="locationId",
        description=(
            "Only this location, not its children. " + FILTER_NOT_FOUND
        ),
    ),
    list_id: QueryInt
    | None = Query(
        None,
        alias="listId",
        description=(
            "Only hits on this public list. A list the user does not "
            "follow is 404 `ID_NOT_FOUND`."
        ),
    ),
    private_list_id: QueryInt
    | None = Query(
        None,
        alias="privateListId",
        description=(
            "Only hits on this list of the company's own. A list the user "
            "does not follow is 404 `ID_NOT_FOUND`. May be sent with "
            "`listId`."
        ),
    ),
    cursor: str | None = CURSOR_QUERY,
    limit: QueryInt | None = LIMIT_QUERY,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    body = await _filtered_get(
        client,
        "restricted-list-hits/",
        {
            "location_id": location_id,
            "list_id": list_id,
            "private_list_id": private_list_id,
            "cursor": cursor,
            "limit": limit,
        },
        _filter_ids(location_id, list_id, private_list_id),
    )
    return _answer(InvMgrListSchema[RestrictedListHitSchema], body)


AUDIT_FIELD_TABLE = (
    "| Object | `field` | Value |\n"
    "|---|---|---|\n"
    "| product | `productName`, `supplier`, `productCode`, `sku`, `ean`, "
    "`upc`, `externalSystemId`, `externalSystemUrl`, "
    "`chemicalNameSynonyms`, `sdsRequestStatus` | text |\n"
    "| product | `isArchived` | boolean |\n"
    "| product | `location` | `{id, name}` |\n"
    "| product | `sds` | `{sdsId, productName, supplier}` |\n"
    "| product | `copiedFromProductId`, `replacedByProductId`, "
    "`replacingProductId` | product id |\n"
    "| location | `name`, `description` | text |\n"
    "| location | `isArchived` | boolean |\n"
    "| location | `parent` | `{id, name}` |\n"
)
DATE_PARAM = (
    "`YYYY-MM-DD` (midnight UTC) or an ISO-8601 datetime (no offset means "
    "UTC)."
)


@router.get(
    "/audit-logs",
    summary="Change history of products and locations",
    description=(
        "What changed on the company's products and locations, newest "
        "first, as the History box in the Inventory Manager app shows it. "
        "Scope `audit:read`. Only products and locations the key's user can "
        "see now: entries of deleted products and of archived or deleted "
        "locations are not shown (archived products are). An entry from "
        "the last few seconds may not be listed yet.\n\n"
        "**Actions.** Product: `create`, `request_create`, `move`, "
        "`archive`, `unarchive`, `match`, `change_sds`, `edit`. Location: "
        "`create`, `archive`, `unarchive`, `edit`.\n\n"
        "**Fields** in `changes` (no other field is shown):\n\n"
        + AUDIT_FIELD_TABLE
        + "\nA value is null when there was none, when it names a product, "
        "location or SDS the key's user cannot see, or when the stored "
        "value cannot be read. A location's name is its name now. "
        "`sdsId` is an opaque token, different on every response.\n\n"
        "**Who.** `user` is the company's user, id and name only. `via`: "
        "`app` (the Inventory Manager app; changes made through the MCP "
        "API also show as `app`), `inv_mgr_api` (this API, with the key's "
        "`apiKeyId`), `system` (a background job) or `sds_manager` (SDS "
        "Manager staff); `user` is null for the last two.\n\n"
        + HEAVY_LIMIT
        + "\n\n"
        + LIST_PAGING
    ),
    response_model=InvMgrListSchema[AuditEntrySchema],
    responses=HEAVY_READ_ERROR_RESPONSES,
)
@limiter.limit("5/minute")
async def audit_logs(
    request: Request,
    location_id: QueryInt
    | None = Query(
        None,
        alias="locationId",
        description=(
            "Only this location's entries and those of its products (not "
            "its children). " + FILTER_NOT_FOUND
        ),
    ),
    product_id: QueryInt
    | None = Query(
        None,
        alias="productId",
        description=(
            "Only this product's entries (no location entries). "
            + FILTER_NOT_FOUND
        ),
    ),
    from_date: str
    | None = Query(
        None,
        alias="fromDate",
        description=DATE_PARAM + " Entries at or after this instant.",
    ),
    to_date: str
    | None = Query(
        None,
        alias="toDate",
        description=(
            DATE_PARAM + " Entries at or before this instant; a date "
            "covers the whole day. Before `fromDate`: 400 `INVALID_REQUEST`"
            " on `toDate`."
        ),
    ),
    cursor: str | None = CURSOR_QUERY,
    limit: QueryInt | None = LIMIT_QUERY,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    body = await _filtered_get(
        client,
        "audit-logs/",
        {
            "location_id": location_id,
            "product_id": product_id,
            "from_date": from_date,
            "to_date": to_date,
            "cursor": cursor,
            "limit": limit,
        },
        _filter_ids(location_id, product_id),
    )
    # `changes` through the public field list before the schema: only the
    # fields reviewed there, each in its own shape.
    items = body.get("items") if isinstance(body, dict) else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                item["changes"] = public_audit_changes(
                    item.get("object_type"), item.get("changes")
                )
    return _answer(InvMgrListSchema[AuditEntrySchema], body)


# -- risk assessments and substitutions (slice 4d) ----------------------

RISK_ASSESSMENT_ID = Path(..., alias="id", description="Risk assessment id.")
SUBSTITUTION_ID = Path(..., alias="id", description="Substitution id.")
FEATURE_FORBIDDEN = {
    403: _error(
        "`PERSONAL_KEY_REQUIRED`, `KEY_INACTIVE` (`details.reason`), "
        "`PLAN_REQUIRED`, `SCOPE_REQUIRED` (`details.requiredScope`), or "
        "`FORBIDDEN` when the company's plan or the user's role does not "
        "include the feature."
    ),
}
FEATURE_LIST_RESPONSES = {
    **INV_MGR_ERROR_RESPONSES,
    **LIST_BAD_REQUEST_RESPONSE,
    **NOT_FOUND_RESPONSE,
    **FEATURE_FORBIDDEN,
}
FEATURE_DETAIL_RESPONSES = {
    **INV_MGR_ERROR_RESPONSES,
    **NOT_FOUND_RESPONSE,
    **FEATURE_FORBIDDEN,
}
RISK_ASSESSMENT_ABOUT = (
    "Risk assessments of the SDSs in the company's library. Scope "
    "`risk_assessments:read`. The company's plan must include risk "
    "assessments and the key's user must have the risk assessment right "
    "in the Inventory Manager app, else 403 `FORBIDDEN`.\n\n"
    "**Which assessments.** An assessment is shown for the locations "
    "where the key's user can read a product (not archived) with that "
    "SDS, and `locations` lists only those locations. A company-level "
    "assessment (one tied to no location) is shown to the company's "
    "Owner and Admins only, with `locations` empty, and only when the "
    "user can read a product with that SDS.\n\n"
    "**Risk levels** are `{value, level}`: the risk value and the short "
    "label (at most two characters) the company's risk matrix gives it. "
    "The label's meaning is set in that matrix, not by this API. "
    "`highestRisks` holds the company's highest health, safety and "
    "environment risk for the SDS, each without and with PPE.\n\n"
    "No PDF or file link. Free-text notes and measured exposure values "
    "are not included. `sdsId` is an opaque token, different on every "
    "response for the same SDS."
)
RISK_ASSESSMENT_DETAIL_FIELDS = (
    "`probabilityOfEvent`, `severityOfHarm`, `frequency`, "
    "`personsAtRisk`, `substanceForms`, the texts taken from the SDS "
    "(`usedFor`, `storageRequirements`, `precautionsForSafeHandling`, "
    "`restrictionOnUse`, `transportationRequirements`, `disposal`, "
    "`hazardAndPrecautionaryStatements`) and `hazards`, each with its risk "
    "without and with PPE and the PPE and controls chosen"
)
SUBSTITUTION_ABOUT = (
    "Substitutions: replacing a product with a safer one, or eliminating "
    "it. Scope `substitution:read`. The company's plan must include "
    "substitutions and the key's user must have the substitution right in "
    "the Inventory Manager app, else 403 `FORBIDDEN`.\n\n"
    "**Which substitutions.** Those whose replaced product "
    "(`substitutedProduct`) the key's user can read, archived products "
    "included (completing a substitution often archives it). "
    "`replacementProduct` is null when there is none or when the user "
    "cannot read it.\n\n"
    "`status`: " + SUBSTITUTION_STATUS_DOC + " `type`: `substitution` or "
    "`elimination`. `approval` is the latest approval request "
    "(`decision`: `pending`, `approved`, `rejected` or `withdrawn`), or "
    "null. People are id and name only. The products' `sdsId` are opaque "
    "tokens, different on every response for the same SDS."
)
FEATURE_FILTER = (
    "Unknown or not readable by the key's user: 404 `ID_NOT_FOUND` with "
    "the id in `details.ids`."
)


@router.get(
    "/risk-assessments",
    summary="Risk assessments",
    description=(
        RISK_ASSESSMENT_ABOUT + "\n\n"
        "**Fields.** The list has the summary of each assessment: the SDS, "
        "`status`, `locations` with their risks, `highestRisks`, who "
        "created and approved it, and when. "
        "`GET /risk-assessments/{id}` adds "
        + RISK_ASSESSMENT_DETAIL_FIELDS
        + ".\n\nSorted by `id`. `totalCount` is counted when the first page "
        "is read and repeated on later pages. " + LIST_PAGING
    ),
    response_model=InvMgrListSchema[RiskAssessmentSchema],
    responses=FEATURE_LIST_RESPONSES,
)
@limiter.limit("5/minute")
async def risk_assessments(
    request: Request,
    location_id: QueryInt
    | None = Query(
        None,
        alias="locationId",
        description=(
            "Only assessments shown for this location (not its children; "
            "never a company-level one). " + FEATURE_FILTER
        ),
    ),
    product_id: QueryInt
    | None = Query(
        None,
        alias="productId",
        description=(
            "Only the assessment of this product's SDS, shown for the "
            "product's location (never a company-level one). " + FEATURE_FILTER
        ),
    ),
    cursor: str | None = CURSOR_QUERY,
    limit: QueryInt | None = LIMIT_QUERY,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    return await _list_page(
        client,
        "risk-assessments/",
        RiskAssessmentSchema,
        {
            "location_id": location_id,
            "product_id": product_id,
            "cursor": cursor,
            "limit": limit,
        },
        _filter_ids(location_id, product_id),
    )


@router.get(
    "/risk-assessments/{id}",
    summary="One risk assessment",
    description=(
        RISK_ASSESSMENT_ABOUT + "\n\n"
        "**Fields.** The list's fields, plus "
        + RISK_ASSESSMENT_DETAIL_FIELDS
        + ".\n\nAn id the key's user cannot read (another company's, only "
        "in locations the user cannot read, or gone) is 404 "
        "`ID_NOT_FOUND` with the id in `details.ids`.\n\n" + NO_QUERY_RULE
    ),
    response_model=RiskAssessmentDetailSchema,
    responses=FEATURE_DETAIL_RESPONSES,
)
@limiter.limit("5/minute")
async def risk_assessment(
    request: Request,
    assessment_id: QueryInt = RISK_ASSESSMENT_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(assessment_id)
    return _answer(
        RiskAssessmentDetailSchema,
        await _filtered_get(
            client, f"risk-assessments/{pk}/", {}, _path_ids(pk)
        ),
    )


@router.get(
    "/substitutions",
    summary="Substitutions",
    description=(
        SUBSTITUTION_ABOUT
        + "\n\nSorted by `id`. `totalCount` is counted when the first page "
        "is read and repeated on later pages. " + LIST_PAGING
    ),
    response_model=InvMgrListSchema[SubstitutionSchema],
    responses=FEATURE_LIST_RESPONSES,
)
@limiter.limit("5/minute")
async def substitutions(
    request: Request,
    location_id: QueryInt
    | None = Query(
        None,
        alias="locationId",
        description=(
            "Only substitutions whose replaced product is in this location "
            "(not its children). " + FEATURE_FILTER
        ),
    ),
    product_id: QueryInt
    | None = Query(
        None,
        alias="productId",
        description=(
            "Only substitutions of this replaced product. " + FEATURE_FILTER
        ),
    ),
    cursor: str | None = CURSOR_QUERY,
    limit: QueryInt | None = LIMIT_QUERY,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    return await _list_page(
        client,
        "substitutions/",
        SubstitutionSchema,
        {
            "location_id": location_id,
            "product_id": product_id,
            "cursor": cursor,
            "limit": limit,
        },
        _filter_ids(location_id, product_id),
    )


@router.get(
    "/substitutions/{id}",
    summary="One substitution",
    description=(
        SUBSTITUTION_ABOUT + "\n\nThe same fields as the list. An id the "
        "key's user cannot read (another company's, the replaced product "
        "not readable, or gone) is 404 `ID_NOT_FOUND` with the id in "
        "`details.ids`.\n\n" + NO_QUERY_RULE
    ),
    response_model=SubstitutionSchema,
    responses=FEATURE_DETAIL_RESPONSES,
)
@limiter.limit("5/minute")
async def substitution(
    request: Request,
    substitution_id: QueryInt = SUBSTITUTION_ID,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    pk = _path_id(substitution_id)
    return _answer(
        SubstitutionSchema,
        await _filtered_get(client, f"substitutions/{pk}/", {}, _path_ids(pk)),
    )


# -- product-list upload (slice 4e) --------------------------------------


def _required(schema: type[InvMgrBodySchema]) -> tuple[str, ...]:
    return tuple(
        field.alias for field in schema.__fields__.values() if field.required
    )


UPLOAD_ROW = ProductListUploadBodySchema.__fields__["rows"].type_
UPLOAD_REQUIRED = _required(ProductListUploadBodySchema)
UPLOAD_ROW_REQUIRED = _required(UPLOAD_ROW)


def _upload_row(index: int, row: object) -> InvMgrBodySchema:
    """One row, in sdsadmin's order: an object, then an unknown field
    (first alphabetically), then a missing one, then the types. Each is
    400 INVALID_REQUEST with `details.row`, the row's 0-based index."""
    if not isinstance(row, dict):
        raise _invalid("rows", row=index)
    known = {field.alias for field in UPLOAD_ROW.__fields__.values()}
    unknown = sorted(set(row) - known)
    if unknown:
        raise _invalid(unknown[0], row=index)
    for name in UPLOAD_ROW_REQUIRED:
        if name not in row:
            raise _invalid(name, row=index)
    try:
        return UPLOAD_ROW.parse_obj(row)
    except ValidationError as error:
        raise _invalid(str(error.errors()[0]["loc"][0]), row=index)


def _product_list_body(raw: bytes) -> dict:
    """The upstream body of `POST /product-lists`: `_write_body`'s checks
    on the top level (unknown, then missing, then types), and each row
    checked on its own, in order, before the types, so a row is never
    coerced. Each row is checked once: the top level takes the checked
    rows as they are. Only the fields sent go upstream, under sdsadmin's
    names."""
    body = _json_object(raw)
    _refuse_unknown(body, ProductListUploadBodySchema)
    for name in UPLOAD_REQUIRED:
        if name not in body:
            raise _invalid(name)
    rows = body["rows"]
    if isinstance(rows, list):
        body["rows"] = [_upload_row(i, row) for i, row in enumerate(rows)]
    try:
        parsed = ProductListUploadBodySchema.parse_obj(body)
    except ValidationError as error:
        raise _invalid(str(error.errors()[0]["loc"][0]))
    return parsed.dict(exclude_unset=True)


def _compact_json(body: dict) -> bytes:
    """`body` as compact UTF-8 JSON (no spaces, text as UTF-8, not
    `\\uXXXX`): never longer than the JSON it was parsed from, so a body
    within the gateway's limit stays within the backend's. Text that is
    not valid Unicode (a lone surrogate escape) is 400 INVALID_REQUEST."""
    try:
        return json.dumps(
            body, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
    except UnicodeEncodeError:
        raise _invalid()


PRODUCT_LIST_UPLOAD_BAD_REQUEST = _error(
    "`INVALID_REQUEST`, with `details.field`: the field that is wrong, "
    "missing or unknown (`body` when the body is not a JSON object or is "
    "over 25 MB; `rows` when there is no row). For a field of a row, "
    "`details.row` is the row's 0-based index in `rows`. A text with `<` "
    "or `>` also has `details.reason` `html`. `LIMIT_TOO_HIGH` when there "
    "are more rows than the plan's SDS limit (`details.field` `rows`, the "
    "limit in `details.max`). Nothing was stored."
)
PRODUCT_LIST_TIMEOUT = (
    "A 504 `UPSTREAM_TIMEOUT` means the gateway stopped waiting and the "
    "list may have been made: look for it with `GET /product-lists` (the "
    "newest lists, by `name` and `createdAt`) before sending it again."
)
PRODUCT_LIST_UPLOAD_CONFLICTS = _error(
    "`PLAN_LIMIT_REACHED`: the plan has fewer free slots than the rows "
    "sent. `PRODUCT_LIST_IN_PROGRESS`: an earlier upload of the company is "
    "still being processed; `details.productListId` is its id (follow it "
    "with `GET /product-lists/{id}`), or null when another call is still "
    "storing its list. Send the list again when that upload has finished. "
    "Nothing was stored."
)


@router.post(
    "/product-lists",
    summary="Upload a product list",
    description=(
        "One call uploads the rows and starts matching them to SDSs in the "
        "location `locationId`. The answer is **202** with the new list "
        "(`status` `in_progress`), in the `GET /product-lists/{id}` shape. "
        "Follow it with `GET /product-lists/{id}` until `status` is "
        "`completed`, then `GET /product-lists/{id}/items` for each row's "
        "`state` and its `productId` or `sdsRequestId`. Match the rows to "
        "yours by `externalSystemId`.\n\n"
        "A matched row becomes a product in the location. It counts on the "
        "company's 30-day add quota, shared with the MCP API, only when its "
        "SDS is new to the company's library. An unmatched row becomes an "
        "open SDS request.\n\n"
        "When the add quota or the plan's SDS limit is reached, the run "
        "stops: `stoppedReason` (`quota_exceeded` or `plan_limit_reached`) "
        "and `stoppedAtRow` (0-based index into the `rows` sent) say why "
        "and where. That row and the later ones stay open SDS requests and "
        "can be matched later (`POST /sds-requests/{id}/match`). This is "
        "not an error on the upload.\n\n"
        "One upload at a time per company: while an earlier upload made "
        "through this API is still being processed (`status` "
        "`in_progress`), a new one is refused with 409 "
        "`PRODUCT_LIST_IN_PROGRESS` and the earlier list's id in "
        "`details.productListId`; nothing is stored. Lists made in the "
        "Inventory Manager app do not count.\n\n"
        "Sending the same list again makes a new list; rows already in the "
        "location are skipped. Rows that repeat product, supplier and code "
        "are merged. " + PRODUCT_LIST_TIMEOUT + "\n\n"
        "`ean` and `upc` cannot be set here (unknown fields, 400): set them "
        "with `PATCH /products/{id}` on your own SDS. The text may not "
        "contain `<` or `>` (400 `INVALID_REQUEST`, `details.reason` "
        "`html`). One call takes at most as many rows as the plan's SDS "
        "limit (at most 30,000 rows for a plan without an SDS limit); a "
        "call over it is refused with 400 "
        "`LIMIT_TOO_HIGH` and the limit in `details.max`. The body is at "
        "most 25 MB: send a list that does not fit as several calls. The "
        "rows are matched in the order sent.\n\n"
        "Needs both scopes `product_list:write` and `product:write`. The "
        "key's user must be Owner or Admin, have the \"import product "
        'list" right, and be allowed to add SDSs in the location in the '
        "Inventory Manager app (else 403 `FORBIDDEN`). A location the user "
        "cannot see is 404 `ID_NOT_FOUND` with `locationId` in "
        "`details.ids`. When the plan has fewer free slots than the rows "
        "sent, the answer is 409 `PLAN_LIMIT_REACHED` and nothing is "
        "stored.\n\n" + HEAVY_LIMIT
    ),
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ProductListSchema,
    responses={
        202: {"description": "The new list, `status` `in_progress`."},
        **HEAVY_READ_ERROR_RESPONSES,
        400: PRODUCT_LIST_UPLOAD_BAD_REQUEST,
        409: PRODUCT_LIST_UPLOAD_CONFLICTS,
        504: _error(f"`{UPSTREAM_TIMEOUT}`. " + PRODUCT_LIST_TIMEOUT),
    },
    openapi_extra=_body_doc(
        ProductListUploadBodySchema, PRODUCT_LIST_UPLOAD_EXAMPLE
    ),
)
@limiter.limit("5/minute")
async def upload_product_list(
    request: Request,
    response: Response,
    client: InvMgrAPIClient = inv_mgr_client_dependency,
):
    limit = settings.INV_MGR_MAX_PRODUCT_LIST_BODY_BYTES
    _check_declared_length(request, limit)
    # As by-pdf: a key the failed-key guard has not seen work is proven
    # with one `GET me/` before the body is read.
    await client.prove_key()
    body = _product_list_body(await _read_body(request, limit))
    try:
        return await _write(
            response,
            client,
            "POST",
            "product-lists/",
            body,
            ProductListSchema,
            ACCEPTED,
            _sent_ids(*_location_ids(body)),
            # A second call makes a second list.
            repeatable=False,
            content=_compact_json(body),
        )
    except InvMgrAPIError as error:
        if error.status_code == status.HTTP_413_REQUEST_ENTITY_TOO_LARGE:
            # The backend refused the size: the gateway's own answer.
            raise _body_too_large()
        raise


class InvMgrTrailingSlashMiddleware:
    """Serves `/inv-mgr/v1/me/` as `/inv-mgr/v1/me`. Starlette's
    `redirect_slashes` would answer a 307 whose `Location` is built from
    the request URL, which behind the proxy can be `http://`: a client
    following it would resend its key in clear text. No `/inv-mgr/` route
    ends in `/`, so after this no `/inv-mgr/` request is redirected.
    Every other path is untouched."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "http":
            path = scope["path"]
            stripped = path.rstrip("/")
            if stripped != path and stripped.startswith(INV_MGR_PATH_PREFIX):
                scope = {**scope, "path": stripped}
                if scope.get("raw_path"):
                    scope["raw_path"] = scope["raw_path"].rstrip(b"/")
        await self.app(scope, receive, send)


# Examples set after the schema is built: FastAPI drops null values from
# examples (exclude_none), and a null field is part of the contract.
LOCATION_EXAMPLE = LOCATIONS_EXAMPLE["items"][0]
PRODUCT_EXAMPLE = PRODUCTS_EXAMPLE["items"][0]
OPENAPI_EXAMPLES = {
    ("/inv-mgr/v1/me", "get"): MeSchema.Config.schema_extra["example"],
    ("/inv-mgr/v1/locations", "get"): LOCATIONS_EXAMPLE,
    ("/inv-mgr/v1/products", "get"): PRODUCTS_EXAMPLE,
    ("/inv-mgr/v1/products/sds", "post"): PRODUCT_SDS_EXAMPLE,
    ("/inv-mgr/v1/locations", "post"): LOCATION_EXAMPLE,
    ("/inv-mgr/v1/locations/{id}", "patch"): LOCATION_EXAMPLE,
    ("/inv-mgr/v1/products/{id}", "patch"): PRODUCT_EXAMPLE,
    ("/inv-mgr/v1/products/{id}/move", "post"): PRODUCT_EXAMPLE,
    ("/inv-mgr/v1/products/{id}/copy", "post"): PRODUCT_EXAMPLE,
    ("/inv-mgr/v1/products/{id}/archive", "post"): {
        **PRODUCT_EXAMPLE,
        "isArchived": True,
    },
    ("/inv-mgr/v1/products/{id}/restore", "post"): PRODUCT_EXAMPLE,
    # The same example on the 201 (added) and the 200 (already there).
    ("/inv-mgr/v1/products/by-sds-id", "post"): PRODUCT_EXAMPLE,
    # A new product id, on the newer SDS; the old product is archived.
    ("/inv-mgr/v1/products/{id}/use-newer-sds", "post"): {
        **PRODUCT_EXAMPLE,
        "id": 5502,
        "revisionDate": "2026-05-01",
        "updatedAt": "2026-06-02T09:30:00.000000Z",
        "hasNewerVersion": False,
        "newerSdsId": None,
        "newerRevisionDate": None,
    },
    ("/inv-mgr/v1/products/{id}/dismiss-newer-sds", "post"): {
        **PRODUCT_EXAMPLE,
        "hasNewerVersion": False,
        "newerSdsId": None,
        "newerRevisionDate": None,
    },
    ("/inv-mgr/v1/products/by-url", "post"): UPLOAD_PROCESSING_EXAMPLE,
    ("/inv-mgr/v1/products/by-pdf", "post"): UPLOAD_PROCESSING_EXAMPLE,
    ("/inv-mgr/v1/products/uploads/{uploadId}", "get"): (
        UPLOAD_SUCCEEDED_EXAMPLE
    ),
    ("/inv-mgr/v1/sds-search", "get"): SDS_SEARCH_EXAMPLE,
    ("/inv-mgr/v1/sds-requests", "get"): SDS_REQUESTS_EXAMPLE,
    ("/inv-mgr/v1/sds-requests/{id}", "get"): SDS_REQUEST_EXAMPLE,
    ("/inv-mgr/v1/sds-requests", "post"): SDS_REQUEST_CREATED_EXAMPLE,
    ("/inv-mgr/v1/sds-requests/{id}/match", "post"): (
        SDS_REQUEST_MATCH_EXAMPLE
    ),
    ("/inv-mgr/v1/product-lists", "get"): PRODUCT_LISTS_EXAMPLE,
    ("/inv-mgr/v1/product-lists", "post"): PRODUCT_LIST_CREATED_EXAMPLE,
    ("/inv-mgr/v1/product-lists/{id}", "get"): PRODUCT_LIST_EXAMPLE,
    ("/inv-mgr/v1/product-lists/{id}/items", "get"): (
        PRODUCT_LIST_ROWS_EXAMPLE
    ),
    ("/inv-mgr/v1/restricted-list-hits", "get"): RESTRICTED_LIST_HITS_EXAMPLE,
    ("/inv-mgr/v1/audit-logs", "get"): AUDIT_LOGS_EXAMPLE,
    ("/inv-mgr/v1/risk-assessments", "get"): RISK_ASSESSMENTS_EXAMPLE,
    ("/inv-mgr/v1/risk-assessments/{id}", "get"): (
        RISK_ASSESSMENT_DETAIL_EXAMPLE
    ),
    ("/inv-mgr/v1/substitutions", "get"): SUBSTITUTIONS_EXAMPLE,
    ("/inv-mgr/v1/substitutions/{id}", "get"): SUBSTITUTION_EXAMPLE,
}


def finish_inv_mgr_openapi(schema: dict) -> dict:
    """FastAPI documents a 422 on every route with parameters; /inv-mgr/
    answers a validation error with 400 INVALID_REQUEST instead, so the
    422 goes, on /inv-mgr/ only. The success examples (200, or 201 on a
    create; both on a route that answers either) get their null fields
    back."""
    paths = schema.get("paths", {})
    for path, operations in paths.items():
        if not path.startswith(INV_MGR_PATH_PREFIX):
            continue
        for operation in operations.values():
            operation.get("responses", {}).pop("422", None)
    for (path, method), example in OPENAPI_EXAMPLES.items():
        operation = paths.get(path, {}).get(method)
        if operation is None:
            continue
        for code, answer in operation["responses"].items():
            if code.startswith("2"):
                content = answer["content"]["application/json"]
                content["example"] = copy.deepcopy(example)
    return schema
