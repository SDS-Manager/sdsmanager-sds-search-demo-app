"""Public INV MGR API schemas (DIMA-11408).

JSON names are camelCase (alias); fields are snake_case so a model is
built straight from the upstream sdsadmin body.
"""

import logging
from enum import Enum
from typing import Generic, TypeVar, Union
from uuid import UUID

from pydantic import (
    BaseModel,
    Extra,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    constr,
    validator,
)
from pydantic.generics import GenericModel
from starlette import status

from app.core.config import settings
from app.exceptions.inv_mgr import ID_NOT_FOUND, InvMgrAPIError, to_camel
from app.exceptions.sds_api import SDSAPIInternalError
from app.utils import decrypt_to_number, encrypt_number

logger = logging.getLogger(__name__)

T = TypeVar("T")


class InvMgrSchema(BaseModel):
    class Config:
        alias_generator = to_camel
        allow_population_by_field_name = True


class InvMgrErrorSchema(BaseModel):
    message: str = Field(..., example="KEY_INVALID")
    details: dict = Field(default_factory=dict, example={})


class InvMgrListSchema(GenericModel, Generic[T]):
    """The list envelope of every INV MGR API list route."""

    items: list[T]
    total_count: int
    has_more: bool
    next_cursor: str | None = None

    class Config:
        alias_generator = to_camel
        allow_population_by_field_name = True


class OpaqueSdsId(str):
    """An SDS id on the way out: the upstream integer (1 or more) becomes
    a Fernet token, different on every response. Anything else from
    upstream (a string, a boolean, 0) is refused, so a required field
    makes the answer 503 UNAVAILABLE (`_answer`). A token this gateway
    already made is kept: FastAPI validates the answer again against the
    response model, and upstream JSON can never hold an OpaqueSdsId."""

    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    @classmethod
    def __modify_schema__(cls, field_schema):
        field_schema.update(
            type="string",
            description=(
                "Opaque SDS id. Different on every response; any token "
                "for the same SDS is accepted."
            ),
        )

    @classmethod
    def validate(cls, value):
        if isinstance(value, cls):
            return value
        if type(value) is int and value >= 1:
            return cls(encrypt_number(value, settings.SECRET_KEY).decode())
        raise TypeError("SDS id must be a positive integer")


class SdsIdInput(int):
    """An SDS id on the way in: an OpaqueSdsId token becomes the integer
    sdsadmin needs. A bad, foreign or plain-number id is 404 ID_NOT_FOUND
    (the /sds routes answer 400 here; /inv-mgr/ does not say whether an
    id exists)."""

    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    @classmethod
    def __modify_schema__(cls, field_schema):
        field_schema.update(
            type="string",
            description="Opaque SDS id, as returned by this API.",
        )

    @classmethod
    def validate(cls, value):
        if isinstance(value, str) and value and not value.isdigit():
            try:
                return cls(decrypt_to_number(value, settings.SECRET_KEY))
            except SDSAPIInternalError:
                pass
        details = {"ids": [value]} if isinstance(value, str) else {}
        raise InvMgrAPIError(status.HTTP_404_NOT_FOUND, ID_NOT_FOUND, details)


class MeSchema(InvMgrSchema):
    """The key and its user, and the company's monthly global search
    balance (`GET /sds-search`). The six `globalSearch*` fields are null
    when the backend does not send them yet (a rolling deploy)."""

    user_id: int
    customer_id: int | None
    key_hint: str
    key_kind: str
    scopes: list[str]
    global_search_limit: int | None = Field(
        None,
        description=(
            "The most searches the company can hold this month (UTC), "
            "shared by all its keys. Recomputed on each call; it falls "
            "as the library fills."
        ),
    )
    global_search_remaining: int | None = Field(
        None,
        description=(
            "Searches left this month. Each counted search takes one. "
            "Never above `globalSearchLimit` and never below 0; it rises "
            "only on a plan upgrade or a grant from SDS Manager."
        ),
    )
    global_search_resets_at: str | None = Field(
        None,
        description=(
            "When the count starts again: the first day of next month, "
            "ISO 8601 UTC (`2027-01-01T00:00:00Z`)."
        ),
    )
    global_search_staff_grant: int | None = Field(
        None,
        description=(
            "A monthly allowance SDS Manager staff granted, while it "
            "applies; null otherwise. `globalSearchLimit` is never below "
            "it."
        ),
    )
    global_search_staff_grant_ends_on: str | None = Field(
        None,
        description=(
            "Last day (UTC, `YYYY-MM-DD`, inclusive) the staff grant "
            "applies; null when no grant applies."
        ),
    )
    # Plan, library counts and the add cap (slice 4a). Each is null when
    # the backend does not send it yet (a rolling deploy).
    permissions: list[str] | None = Field(
        None,
        description=(
            "The user's rights in the Inventory Manager app (role and "
            "plan) that matter to this API, sorted: `add_substance`, "
            "`allowed_to_archive_sds`, `move_sds`, `import_product_list`, "
            "`edit_sds`, `add_location`, `access_mcp_chat_agent`. More may "
            "come. Rights per location are not in it."
        ),
    )
    plan_name: str | None = Field(
        None,
        description="The company's Inventory Manager plan code, e.g. `pro`.",
    )
    is_trial: bool | None = Field(
        None, description="The plan is a trial period."
    )
    plan_sds_limit: int | None = Field(
        None,
        description=(
            "Products the plan allows in the library (one SDS in three "
            "locations counts 3). Null when unlimited."
        ),
    )
    sds_count: int | None = Field(
        None,
        description=(
            "Active products in every location of the company, the number "
            "`planSdsLimit` is checked against."
        ),
    )
    plan_sds_remaining: int | None = Field(
        None,
        description=(
            "`planSdsLimit` minus `sdsCount`, never below 0. Null when "
            "unlimited."
        ),
    )
    sds_request_count: int | None = Field(
        None,
        description="Open SDS requests of the company, every location.",
    )
    add_limit: int | None = Field(
        None,
        description=(
            "New SDSs the company may add in `addWindowDays` days, shared "
            "with the MCP API (`POST /products/by-sds-id`, by URL, by PDF)."
        ),
    )
    add_used: int | None = Field(
        None, description="Counted adds in the last `addWindowDays` days."
    )
    add_remaining: int | None = Field(
        None,
        description="`addLimit` minus `addUsed`, never below 0.",
    )
    add_resets_at: str | None = Field(
        None,
        description=(
            "When the next add slot frees (ISO 8601 UTC); null when one is "
            "free now or `addLimit` is 0."
        ),
    )
    add_window_days: int | None = Field(
        None, description="Length of the add window in days (30)."
    )

    class Config:
        schema_extra = {
            "example": {
                "userId": 4711,
                "customerId": 1203,
                "keyHint": "a1b2c3d4****9f2c",
                "keyKind": "personal",
                "scopes": ["location:read", "sds:read", "global_search:read"],
                "globalSearchLimit": 500,
                "globalSearchRemaining": 488,
                "globalSearchResetsAt": "2027-01-01T00:00:00Z",
                "globalSearchStaffGrant": None,
                "globalSearchStaffGrantEndsOn": None,
                "permissions": [
                    "add_substance",
                    "edit_sds",
                    "import_product_list",
                    "move_sds",
                ],
                "planName": "pro",
                "isTrial": False,
                "planSdsLimit": 1000,
                "sdsCount": 412,
                "planSdsRemaining": 588,
                "sdsRequestCount": 7,
                "addLimit": 100,
                "addUsed": 3,
                "addRemaining": 97,
                "addResetsAt": None,
                "addWindowDays": 30,
            }
        }


class QueryInt(str):
    """An integer query parameter, documented as one but forwarded as
    sent: sdsadmin validates it (range, maximum) and its error is mapped,
    so the gateway and sdsadmin never disagree."""

    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    @classmethod
    def __modify_schema__(cls, field_schema):
        field_schema.update(type="integer")

    @classmethod
    def validate(cls, value):
        return cls(value)


class QueryBool(str):
    """A boolean query parameter. `true` / `false` (any case, spaces
    trimmed) go upstream as `true` / `false`; any other value is
    forwarded as sent, so sdsadmin answers it with its own 400."""

    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    @classmethod
    def __modify_schema__(cls, field_schema):
        field_schema.update(type="boolean")

    @classmethod
    def validate(cls, value):
        value = str(value)
        normalized = value.strip().lower()
        return cls(normalized if normalized in ("true", "false") else value)


# A Fernet token as an example only; real tokens differ on every response.
EXAMPLE_SDS_ID = (
    "gAAAAABnWx1kq3V0Zk9rS2hJbVpYcG5aR0Z1ZEdsdmJpOWpZbUZ5WkdGMFpTOXBi"
    "WEJ2Y25RPQ=="
)


class LocationInPathSchema(InvMgrSchema):
    id: int
    parent_id: int | None
    name: str


class LocationSchema(InvMgrSchema):
    id: int
    parent_id: int | None = Field(
        ...,
        description=(
            "Null when the location has no parent or the key's user cannot "
            "access the parent."
        ),
    )
    name: str
    description: str
    created_date: str | None = Field(None, description="`YYYY-MM-DD`.")
    path: str = Field(
        ...,
        description=(
            "Names joined with ` > `, from the first ancestor the user can "
            "access down to this location."
        ),
    )
    locations_in_path: list[LocationInPathSchema]


LOCATIONS_EXAMPLE = {
    "items": [
        {
            "id": 12,
            "parentId": 7,
            "name": "Room 1",
            "description": "",
            "createdDate": "2026-01-31",
            "path": "Site > Building > Room 1",
            "locationsInPath": [
                {"id": 3, "parentId": None, "name": "Site"},
                {"id": 7, "parentId": 3, "name": "Building"},
                {"id": 12, "parentId": 7, "name": "Room 1"},
            ],
        }
    ],
    "totalCount": 1,
    "hasMore": False,
    "nextCursor": None,
}


class ProductListItemSchema(InvMgrSchema):
    id: int = Field(..., description="Library product id.")
    sds_id: OpaqueSdsId
    product_name: str | None
    supplier: str | None
    product_code: str | None
    sku: str | None = Field(None, description="May hold several values.")
    ean: str | None
    upc: str | None
    external_system_id: str | None
    revision_date: str | None = Field(None, description="`YYYY-MM-DD`.")
    language: str | None
    location_id: int | None
    signal_word: str | None
    updated_at: str | None = Field(
        None, description="ISO-8601 UTC, e.g. `2026-03-01T08:00:00.123456Z`."
    )
    is_archived: bool
    has_newer_version: bool
    newer_sds_id: OpaqueSdsId | None
    newer_revision_date: str | None = Field(None, description="`YYYY-MM-DD`.")
    is_hazardous: bool = Field(
        ...,
        description="On one of the customer's chosen regulation lists.",
    )


PRODUCTS_EXAMPLE = {
    "items": [
        {
            "id": 5501,
            "sdsId": EXAMPLE_SDS_ID,
            "productName": "Acetone",
            "supplier": "Acme Chemicals",
            "productCode": "A-100",
            "sku": "SKU-1, SKU-2",
            "ean": "7340165034308",
            "upc": None,
            "externalSystemId": "ERP-9",
            "revisionDate": "2026-01-01",
            "language": "no",
            "locationId": 12,
            "signalWord": "Danger",
            "updatedAt": "2026-03-01T08:00:00.123456Z",
            "isArchived": False,
            "hasNewerVersion": True,
            "newerSdsId": EXAMPLE_SDS_ID,
            "newerRevisionDate": "2026-05-01",
            "isHazardous": False,
        }
    ],
    "totalCount": 1,
    "hasMore": False,
    "nextCursor": None,
}


# Documents the body only: the route forwards it as sent, so sdsadmin
# decides what is valid.
class ProductSdsBodySchema(BaseModel):
    ids: list[int] = Field(
        ...,
        description="Library product ids, at most 10 by default.",
        example=[5501, 5502],
    )

    class Config:
        extra = Extra.forbid


class InvMgrBodySchema(InvMgrSchema):
    """A write route's JSON body: camelCase names only (a snake_case name
    is an unknown field), nothing else. Types only: sdsadmin checks the
    values (lengths, blank names) and its `field` is mapped back."""

    class Config:
        allow_population_by_field_name = False
        extra = Extra.forbid


class LocationCreateBodySchema(InvMgrBodySchema):
    name: StrictStr = Field(..., example="Room 2")
    parent_id: StrictInt | None = Field(
        None,
        description="The parent location. Null or absent: a root location.",
        example=7,
    )


class LocationUpdateBodySchema(InvMgrBodySchema):
    name: StrictStr | None = Field(None, example="Room 2B")
    description: StrictStr | None = Field(
        None, description='May be `""`.', example="Second floor"
    )
    parent_id: StrictInt | None = Field(
        None,
        description=(
            "The new parent location. `null` makes it a root location; "
            "leave it out to keep the parent."
        ),
        example=3,
    )


class ProductUpdateBodySchema(InvMgrBodySchema):
    product_name: StrictStr | None = Field(None, example="Acetone 99%")
    chemical_name_synonyms: StrictStr | None = Field(
        None, example="Dimethyl ketone"
    )
    sku: StrictStr | None = Field(None, example="SKU-1")
    external_system_id: StrictStr | None = Field(None, example="ERP-9")
    external_system_url: StrictStr | None = Field(
        None, example="https://erp.example.test/items/9"
    )
    ean: StrictStr | None = Field(
        None,
        description="EAN on the customer’s library product.",
        example="7340165034308",
    )
    upc: StrictStr | None = Field(None, description="As `ean`.", example="")


class ProductLocationBodySchema(InvMgrBodySchema):
    location_id: StrictInt = Field(
        ..., description="The destination location.", example=14
    )


OPAQUE_SDS_ID_INPUT = (
    "Opaque SDS id (`sdsId` / `newerSdsId` from this API). A value that is "
    "not one is 400 `INVALID_REQUEST` naming this field."
)


class ProductBySdsIdBodySchema(InvMgrBodySchema):
    sds_id: StrictStr = Field(
        ..., description=OPAQUE_SDS_ID_INPUT, example=EXAMPLE_SDS_ID
    )
    location_id: StrictInt = Field(
        ..., description="The location to add the SDS to.", example=12
    )


class NewerSdsBodySchema(InvMgrBodySchema):
    newer_sds_id: StrictStr = Field(
        ...,
        description=(
            OPAQUE_SDS_ID_INPUT + " Send the `newerSdsId` of this product "
            "from `GET /products`."
        ),
        example=EXAMPLE_SDS_ID,
    )


class UseNewerSdsBodySchema(NewerSdsBodySchema):
    apply_to_all_locations: StrictBool = False
    copy_attachments_list: StrictBool = False
    copy_edited_info: StrictBool = False
    copy_info_message: StrictBool = False
    copy_nfpa_and_hmis_value: StrictBool = False


# sdsadmin's limit on `url` (MCP's `sds_url`, upload_views.URL_MAX_LENGTH),
# on the trimmed text.
URL_MAX_LENGTH = 2048


class ProductByUrlBodySchema(InvMgrBodySchema):
    url: constr(
        strict=True, strip_whitespace=True, max_length=URL_MAX_LENGTH
    ) = Field(
        ...,
        description=(
            "An http or https URL of one PDF, at most 2048 characters. "
            "SDS Manager fetches it; an address that is not public is "
            "refused."
        ),
        example="https://www.example.com/sds/acetone-en.pdf",
    )
    location_id: StrictInt = Field(
        ..., description="The location to add the SDS to.", example=12
    )


class EmptyBodySchema(InvMgrBodySchema):
    """No fields: no body, or `{}`."""


class UploadState(str, Enum):
    """`processing` until the upload ends; then `succeeded` or `failed`."""

    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class UploadFailureReason(str, Enum):
    """Why an upload failed (`status: failed`), as sdsadmin sends it.
    `plan_limit_reached`: no free slot in the plan. `archived_in_location`:
    the location holds this SDS as an archived product; restore it.
    `not_an_sds`: the PDF is not a safety data sheet. `no_text_detected`:
    no text could be read from the PDF. `quota_exceeded`: the 30-day add
    quota was used up when the SDS was added (`resetsAt`). `busy`: another
    SDS was being added for the company at that moment; upload again.
    `extraction_failed`: any other failure."""

    PLAN_LIMIT_REACHED = "plan_limit_reached"
    ARCHIVED_IN_LOCATION = "archived_in_location"
    NOT_AN_SDS = "not_an_sds"
    NO_TEXT_DETECTED = "no_text_detected"
    QUOTA_EXCEEDED = "quota_exceeded"
    BUSY = "busy"
    EXTRACTION_FAILED = "extraction_failed"


class UploadStatusSchema(InvMgrSchema):
    """An add by URL or PDF: the 202 answer and `GET
    /products/uploads/{uploadId}`."""

    upload_id: UUID = Field(
        ..., description="Poll `GET /products/uploads/{uploadId}` with it."
    )
    status: UploadState = Field(
        ...,
        description=(
            "`processing`, then `succeeded` or `failed`. Poll until it is "
            "not `processing`."
        ),
    )
    progress: int = Field(
        ..., ge=0, le=100, description="0 to 99 while processing; 100 after."
    )
    product: ProductListItemSchema | None = Field(
        ...,
        description=(
            "On `succeeded`: the product in the `GET /products` item shape "
            "(the existing one when `alreadyInLocation`). Null while "
            "processing, on `failed`, and while the product waits for "
            "approval (`pendingApproval`)."
        ),
    )
    already_in_location: bool = Field(
        ...,
        description=(
            "On `succeeded`: the location already held this SDS, so nothing "
            "was added or counted."
        ),
    )
    pending_approval: bool = Field(
        ...,
        description=(
            "On `succeeded`: the new product waits for approval in the "
            "location, and `GET /products` lists it once approved."
        ),
    )
    reason: UploadFailureReason | None = Field(
        ..., description="On `failed` only; null otherwise."
    )
    resets_at: str | None = Field(
        ...,
        description=(
            "With `reason: quota_exceeded`: when the next add is possible "
            "(ISO 8601 UTC), or null when the quota is 0."
        ),
    )

    @validator("reason", pre=True)
    def known_reason(cls, value):
        # A reason sdsadmin adds later is still a failure: never a 503.
        if value is None or value in UploadFailureReason._value2member_map_:
            return value
        logger.warning("INV MGR API: unknown upload failure reason")
        return UploadFailureReason.EXTRACTION_FAILED


EXAMPLE_UPLOAD_ID = "3f0c2a9e-7b1d-4c55-9a2e-5d8f1b6c4e21"
UPLOAD_PROCESSING_EXAMPLE = {
    "uploadId": EXAMPLE_UPLOAD_ID,
    "status": "processing",
    "progress": 0,
    "product": None,
    "alreadyInLocation": False,
    "pendingApproval": False,
    "reason": None,
    "resetsAt": None,
}
UPLOAD_SUCCEEDED_EXAMPLE = {
    **UPLOAD_PROCESSING_EXAMPLE,
    "status": "succeeded",
    "progress": 100,
    "product": {
        **PRODUCTS_EXAMPLE["items"][0],
        "hasNewerVersion": False,
        "newerSdsId": None,
        "newerRevisionDate": None,
    },
}


class SdsSearchItemSchema(InvMgrSchema):
    """One global search candidate. Not in the library: add it with `POST
    /products/by-sds-id`."""

    sds_id: OpaqueSdsId
    product_name: str | None
    supplier: str | None = Field(
        None, description="The SDS producer, else the manufacturer."
    )
    revision_date: str | None = Field(None, description="`YYYY-MM-DD`.")
    language: str | None = Field(None, description="Language code.")
    product_code: str | None


class SdsSearchSchema(InvMgrSchema):
    """`GET /sds-search`: one list, at most 100, no paging."""

    items: list[SdsSearchItemSchema]


SDS_SEARCH_EXAMPLE = {
    "items": [
        {
            "sdsId": EXAMPLE_SDS_ID,
            "productName": "Acetone",
            "supplier": "Acme Chemicals",
            "revisionDate": "2026-01-01",
            "language": "en",
            "productCode": "A-100",
        },
        {
            "sdsId": EXAMPLE_SDS_ID,
            "productName": "Acetone technical",
            "supplier": "Example Solvents Ltd",
            "revisionDate": None,
            "language": "en",
            "productCode": None,
        },
    ]
}


# -- loose output types --------------------------------------------------
#
# For upstream answers: a value of the wrong type is null, never coerced
# (pydantic would read `"yes"` as true, `True` as 1, `5` as `"5"`). Used
# by slices 4b to 4d; a required field uses a Strict type instead, so a
# wrong type there is 503 UNAVAILABLE (`_answer`).


class LooseStr(str):
    """Text on the way out: a value that is not a string is null."""

    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    @classmethod
    def __modify_schema__(cls, field_schema):
        field_schema.update(type="string")

    @classmethod
    def validate(cls, value):
        return value if isinstance(value, str) else None


class LooseInt(int):
    """An integer on the way out: anything else (a boolean, a float, a
    numeric string) is null."""

    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    @classmethod
    def __modify_schema__(cls, field_schema):
        field_schema.update(type="integer")

    @classmethod
    def validate(cls, value):
        return value if type(value) is int else None


class LooseNumber(float):
    """A number on the way out (integer or decimal, kept as sent);
    anything else is null."""

    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    @classmethod
    def __modify_schema__(cls, field_schema):
        field_schema.update(type="number")

    @classmethod
    def validate(cls, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return value


class LooseBool(int):
    """A boolean on the way out: anything else is null."""

    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    @classmethod
    def __modify_schema__(cls, field_schema):
        field_schema.update(type="boolean")

    @classmethod
    def validate(cls, value):
        return value if isinstance(value, bool) else None


def _object(value: object) -> dict | None:
    return value if isinstance(value, dict) else None


def _objects(value: object) -> list | None:
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, dict)]


def _texts(value: object) -> list | None:
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, str)]


def _user(value: object) -> dict | None:
    """`{id, name}` from an upstream user, or null: built here, so no
    other key survives, and an id that is not an integer is no user."""
    if not isinstance(value, dict) or type(value.get("id")) is not int:
        return None
    name = value.get("name")
    return {"id": value["id"], "name": name if isinstance(name, str) else None}


def _sds_integer(value: object) -> int | OpaqueSdsId | None:
    """The upstream SDS integer, for OpaqueSdsId to encrypt. Anything
    else (a string, a boolean, zero) is null on these optional fields,
    where OpaqueSdsId alone would refuse it. A token this gateway already
    made is kept (see OpaqueSdsId)."""
    if isinstance(value, OpaqueSdsId):
        return value
    return value if type(value) is int and value >= 1 else None


# -- SDS requests and product lists (slice 4a) ---------------------------
#
# The enumerated values (`status`, `state`) are plain strings, passed as
# sdsadmin sends them: they are stored business states the app can
# extend, and a closed enum would turn a new value into a 503.

SDS_REQUEST_STATUS_DOC = (
    "The request's status in the Inventory Manager app, as stored; null "
    "when not set. Known values: `new`, `request_for_product_approval`, "
    "`approved`, `declined`, `completed`, `requested_from_supplier`, "
    "`pending`, `available_on_date`, `sds_not_available`, "
    "`confirmed_on_location`, `reported_as_mismatch`, `needs_review`, "
    "`processing_image`, `ready_to_find_sds`, `failed_to_process_image`, "
    "`sds_binder`, `close_match_rejected`, "
    "`unable_to_match`. New values may appear: treat an unknown one as "
    "open."
)


class UserRefSchema(InvMgrSchema):
    """A user, by id and name only."""

    id: int
    name: str | None = Field(
        None, description="First and last name; null when both are empty."
    )


class SdsRequestSchema(InvMgrSchema):
    """An SDS request: a product the company asked for that has no SDS
    yet. Only what was entered; no SDS data."""

    id: StrictInt = Field(..., description="SDS request id.")
    product_name: LooseStr | None
    supplier: LooseStr | None
    product_code: LooseStr | None
    external_system_id: LooseStr | None
    language: LooseStr | None = Field(
        None, description="Code of the requested language."
    )
    location_id: LooseInt | None
    status: LooseStr | None = Field(None, description=SDS_REQUEST_STATUS_DOC)
    created_by: UserRefSchema | None
    created_at: LooseStr | None = Field(
        None, description="ISO 8601 UTC, e.g. `2026-01-01T08:00:00Z`."
    )
    updated_at: LooseStr | None = Field(
        None, description="ISO 8601 UTC, e.g. `2026-01-01T08:00:00Z`."
    )

    _users = validator("created_by", pre=True, allow_reuse=True)(_user)


# The `stopped_reason` values sdsadmin sends (slice 4e). Anything else is
# null.
PRODUCT_LIST_STOP_REASONS = frozenset({"quota_exceeded", "plan_limit_reached"})


class ProductListSchema(InvMgrSchema):
    """A product list: one import of products into the library."""

    id: int = Field(..., description="Product list id.")
    name: str | None = Field(
        None, description="The list's name (the uploaded file's name)."
    )
    status: str = Field(
        ...,
        description=(
            "Known values: `in_progress`, `completed`, `failed`. New values "
            "may appear."
        ),
    )
    created_by: UserRefSchema | None
    created_at: str | None = Field(
        None, description="ISO 8601 UTC, e.g. `2026-01-01T08:00:00Z`."
    )
    row_count: int = Field(
        ...,
        description=(
            "Rows of the list the key's user can see now. Rows in "
            "locations the user cannot see are not counted."
        ),
    )
    product_count: int = Field(
        ..., description="Of those, rows that are a product with an SDS."
    )
    open_request_count: int = Field(
        ..., description="Of those, rows that are an open SDS request."
    )
    stopped_reason: str | None = Field(
        None,
        description=(
            "Why matching stopped on a list sent with `POST /product-lists`: "
            "`quota_exceeded` (the 30-day add quota is used up) or "
            "`plan_limit_reached` (no free slot in the plan). Null when it "
            "did not stop, and for lists made in the app."
        ),
    )
    stopped_at_row: int | None = Field(
        None,
        description=(
            "With `stoppedReason`: the 0-based index, in the `rows` sent, of "
            "the first row that was not matched. That row and the later "
            "ones are open SDS requests. Null otherwise."
        ),
    )

    @validator("stopped_reason", pre=True)
    def known_stop_reason(cls, value):
        known = isinstance(value, str) and value in PRODUCT_LIST_STOP_REASONS
        return value if known else None

    @validator("stopped_at_row", pre=True)
    def row_index(cls, value):
        return value if type(value) is int and value >= 0 else None


class ProductListRowSchema(InvMgrSchema):
    """One row of a product list, as imported, and what it is now."""

    id: int = Field(..., description="Row id.")
    state: str = Field(
        ...,
        description=(
            "Known values: `in_library` (has an SDS; `productId` is set), "
            "`archived` (archived; `productId` is set when it has an SDS), "
            "`open_request` (no SDS yet; `sdsRequestId` is set), `pending` "
            "(waiting for approval, or an SDS was requested and is not "
            "linked yet; neither id). New values may appear."
        ),
    )
    product_name: str | None
    supplier: str | None
    product_code: str | None
    external_system_id: str | None
    location_id: int | None
    product_id: int | None = Field(
        None,
        description=(
            "Library product id: use it with `POST /products/sds` (scope "
            "`sds:read`)."
        ),
    )
    sds_request_id: int | None = Field(
        None,
        description="SDS request id: use it with `GET /sds-requests/{id}`.",
    )


USER_REF_EXAMPLE = {"id": 77, "name": "Olga Owner"}
SDS_REQUEST_EXAMPLE = {
    "id": 9101,
    "productName": "Acetone",
    "supplier": "Acme Chemicals",
    "productCode": "A-100",
    "externalSystemId": "ERP-1",
    "language": "no",
    "locationId": 12,
    "status": "new",
    "createdBy": USER_REF_EXAMPLE,
    "createdAt": "2026-01-01T08:00:00Z",
    "updatedAt": "2026-01-01T08:00:00Z",
}
SDS_REQUESTS_EXAMPLE = {
    "items": [SDS_REQUEST_EXAMPLE],
    "totalCount": 1,
    "hasMore": False,
    "nextCursor": None,
}
PRODUCT_LIST_EXAMPLE = {
    "id": 501,
    "name": "import_2026.xlsx",
    "status": "completed",
    "createdBy": USER_REF_EXAMPLE,
    "createdAt": "2026-01-01T08:00:00Z",
    "rowCount": 6,
    "productCount": 2,
    "openRequestCount": 2,
    "stoppedReason": None,
    "stoppedAtRow": None,
}
PRODUCT_LISTS_EXAMPLE = {
    "items": [PRODUCT_LIST_EXAMPLE],
    "totalCount": 1,
    "hasMore": False,
    "nextCursor": None,
}
PRODUCT_LIST_ROWS_EXAMPLE = {
    "items": [
        {
            "id": 5501,
            "state": "in_library",
            "productName": "Acetone",
            "supplier": "Acme Chemicals",
            "productCode": "A-100",
            "externalSystemId": "ERP-9",
            "locationId": 12,
            "productId": 5501,
            "sdsRequestId": None,
        },
        {
            "id": 9101,
            "state": "open_request",
            "productName": "Acetone",
            "supplier": "Acme Chemicals",
            "productCode": None,
            "externalSystemId": "ERP-1",
            "locationId": 12,
            "productId": None,
            "sdsRequestId": 9101,
        },
    ],
    "totalCount": 6,
    "hasMore": True,
    "nextCursor": "eyJrIjo5MTAxfQ:1tXyZa:Ab-_c",
}


# -- SDS request writes (slice 4b) --------------------------------------

NO_HTML = "The text may not contain `<` or `>`."


class SdsRequestCreateBodySchema(InvMgrBodySchema):
    """Types only: sdsadmin checks the values (blank, lengths, language
    code, `<` / `>`) and its `field` is mapped back."""

    location_id: StrictInt = Field(
        ..., description="The location to file the request in.", example=12
    )
    product_name: StrictStr = Field(
        ...,
        description="Not blank, at most 255 characters. " + NO_HTML,
        example="Acetone",
    )
    supplier: StrictStr | None = Field(
        None,
        description="Not blank, at most 255 characters. " + NO_HTML,
        example="Acme Chemicals",
    )
    product_code: StrictStr | None = Field(
        None,
        description=('At most 1024 characters; `""` is no code. ' + NO_HTML),
        example="A-100",
    )
    language: StrictStr | None = Field(
        None,
        description="Code of the requested language, e.g. `en`, `no`.",
        example="no",
    )


class SdsRequestMatchBodySchema(InvMgrBodySchema):
    sds_id: StrictStr = Field(
        ..., description=OPAQUE_SDS_ID_INPUT, example=EXAMPLE_SDS_ID
    )
    use_sds_data: StrictBool | None = Field(
        None,
        description=(
            "Default true: the product takes the SDS's product name and "
            "supplier. False keeps the request's own."
        ),
        example=True,
    )


class SdsRequestMatchSchema(InvMgrSchema):
    """The answer of a match: the request is now the product (same id)."""

    sds_request_id: StrictInt = Field(
        ..., description="The request id; also the product's `id` now."
    )
    sds_request_status: LooseStr | None = Field(
        None, description="The request's status now: `completed`."
    )
    product: ProductListItemSchema


SDS_REQUEST_CREATED_EXAMPLE = {
    **SDS_REQUEST_EXAMPLE,
    "externalSystemId": None,
    "status": None,
    "createdAt": "2026-12-12T10:00:00Z",
    "updatedAt": "2026-12-12T10:00:00Z",
}
SDS_REQUEST_MATCH_EXAMPLE = {
    "sdsRequestId": 9101,
    "sdsRequestStatus": "completed",
    "product": {
        **PRODUCTS_EXAMPLE["items"][0],
        "id": 9101,
        "hasNewerVersion": False,
        "newerSdsId": None,
        "newerRevisionDate": None,
    },
}


# -- product-list upload (slice 4e) ---------------------------------------


# Types only: sdsadmin checks the values (blank, lengths, `<` / `>`) and
# its `field` and `row` are mapped back.
class ProductListUploadRowSchema(InvMgrBodySchema):
    """One row of the list."""

    product_name: StrictStr = Field(
        ...,
        description="Not blank, at most 255 characters. " + NO_HTML,
        example="Acetone",
    )
    supplier: StrictStr = Field(
        ...,
        description="Not blank, at most 255 characters. " + NO_HTML,
        example="Acme Chemicals",
    )
    product_code: StrictStr | None = Field(
        None, description=NO_HTML, example="A-100"
    )
    sku: StrictStr | None = Field(None, description=NO_HTML, example="SKU-1")
    external_system_id: StrictStr | None = Field(
        None,
        description=(
            "Your own id for the row: use it to match the rows of "
            "`GET /product-lists/{id}/items` to yours. " + NO_HTML
        ),
        example="ERP-881",
    )
    cas_no: StrictStr | None = Field(
        None, alias="casNumber", description=NO_HTML, example="67-64-1"
    )


class ProductListUploadBodySchema(InvMgrBodySchema):
    location_id: StrictInt = Field(
        ..., description="The location every row goes to.", example=12
    )
    name: StrictStr | None = Field(
        None,
        description=(
            "The list's name, e.g. your own reference: at most 255 "
            "characters, not blank. " + NO_HTML + " Default: `INV MGR API "
            "import` and the date and time (UTC)."
        ),
        example="ERP export 2026-12",
    )
    rows: list[ProductListUploadRowSchema] = Field(
        ...,
        min_items=1,
        description=(
            "At least one row, at most the plan's SDS limit (30,000 for "
            "a plan without an SDS limit); a call over it is refused with "
            "400 `LIMIT_TOO_HIGH` and the limit in `details.max`."
        ),
    )


PRODUCT_LIST_UPLOAD_EXAMPLE = {
    "locationId": 12,
    "name": "ERP export 2026-12",
    "rows": [
        {
            "productName": "Acetone",
            "supplier": "Acme Chemicals",
            "productCode": "A-100",
            "sku": "SKU-1",
            "externalSystemId": "ERP-881",
            "casNumber": "67-64-1",
        },
        {"productName": "Unknown cleaner", "supplier": "Nobody AS"},
    ],
}
PRODUCT_LIST_CREATED_EXAMPLE = {
    **PRODUCT_LIST_EXAMPLE,
    "id": 7001,
    "name": "ERP export 2026-12",
    "status": "in_progress",
    "createdAt": "2026-12-12T10:00:00Z",
    "rowCount": 0,
    "productCount": 0,
    "openRequestCount": 0,
}


# -- restricted-list hits and the audit log (slice 4c) -------------------


class HitProductSchema(InvMgrSchema):
    id: StrictInt = Field(..., description="Library product id.")
    name: LooseStr | None = Field(None, description="The product name shown.")
    location_id: LooseInt | None
    sds_id: OpaqueSdsId | None

    _sds_ids = validator("sds_id", pre=True, allow_reuse=True)(_sds_integer)


class HitSubstanceSchema(InvMgrSchema):
    name: LooseStr | None = Field(None, description="Chemical name.")
    cas_number: LooseStr | None
    ec_number: LooseStr | None


class HitListSchema(InvMgrSchema):
    id: LooseInt | None = Field(
        None,
        description=(
            "The list's id: a public list (`listId`) or, with `isPrivate`, "
            "one of the company's own lists (`privateListId`)."
        ),
    )
    name: LooseStr | None
    short_name: LooseStr | None
    is_private: StrictBool


class RestrictedListHitSchema(InvMgrSchema):
    """One regulated ingredient of one product, on one followed list."""

    product: HitProductSchema
    substance: HitSubstanceSchema
    list: HitListSchema
    concentration: LooseStr | None = Field(
        None, description="As written on the SDS, e.g. `10% - 20%`."
    )
    details: LooseStr | None = Field(
        None,
        description=(
            "The list's own text about the substance (conditions, limits), "
            "or null. There is no separate numeric limit value."
        ),
    )


RESTRICTED_LIST_HITS_EXAMPLE = {
    "items": [
        {
            "product": {
                "id": 5501,
                "name": "Acetone",
                "locationId": 12,
                "sdsId": EXAMPLE_SDS_ID,
            },
            "substance": {
                "name": "Acetone",
                "casNumber": "67-64-1",
                "ecNumber": "200-662-2",
            },
            "list": {
                "id": 7,
                "name": "Example restricted list",
                "shortName": "ERL",
                "isPrivate": False,
            },
            "concentration": "10% - 20%",
            "details": None,
        }
    ],
    "totalCount": 1,
    "hasMore": False,
    "nextCursor": None,
}


class AuditLocationRefSchema(InvMgrSchema):
    """A location named in a change: its name now, not when it changed."""

    id: StrictInt
    name: str | None

    class Config:
        extra = Extra.forbid


class AuditSdsRefSchema(InvMgrSchema):
    """An SDS linked to (or unlinked from) a product."""

    sds_id: OpaqueSdsId
    product_name: str | None
    supplier: str | None

    _sds_ids = validator("sds_id", pre=True, allow_reuse=True)(_sds_integer)

    class Config:
        extra = Extra.forbid


# Text values: a number stored by an old code path is shown as text.
AUDIT_TEXT = "text"
AUDIT_BOOL = "bool"
AUDIT_PRODUCT = "product"
AUDIT_LOCATION = "location"
AUDIT_SDS = "sds"

# sdsadmin's `changes[].field` -> (public `field`, value kind), per
# `object_type`. Only these reach the client; any other field is dropped,
# so a field sdsadmin adds later is not published before it is reviewed
# here. Public names follow GET /products and PATCH /products/{id}.
AUDIT_PRODUCT_FIELDS = {
    "product_name": ("productName", AUDIT_TEXT),
    "supplier": ("supplier", AUDIT_TEXT),
    "product_code": ("productCode", AUDIT_TEXT),
    "sku": ("sku", AUDIT_TEXT),
    "ean": ("ean", AUDIT_TEXT),
    "upc": ("upc", AUDIT_TEXT),
    "external_system_id": ("externalSystemId", AUDIT_TEXT),
    "external_system_url": ("externalSystemUrl", AUDIT_TEXT),
    "chemical_name_synonyms": ("chemicalNameSynonyms", AUDIT_TEXT),
    "sds_request_status": ("sdsRequestStatus", AUDIT_TEXT),
    "is_archived": ("isArchived", AUDIT_BOOL),
    "location": ("location", AUDIT_LOCATION),
    "sds": ("sds", AUDIT_SDS),
    "copied_from_product_id": ("copiedFromProductId", AUDIT_PRODUCT),
    "replaced_by_product_id": ("replacedByProductId", AUDIT_PRODUCT),
    "replacing_product_id": ("replacingProductId", AUDIT_PRODUCT),
}
AUDIT_LOCATION_FIELDS = {
    "name": ("name", AUDIT_TEXT),
    "description": ("description", AUDIT_TEXT),
    "is_archived": ("isArchived", AUDIT_BOOL),
    "parent": ("parent", AUDIT_LOCATION),
}
AUDIT_FIELDS = {
    "product": AUDIT_PRODUCT_FIELDS,
    "location": AUDIT_LOCATION_FIELDS,
}


def _audit_text(value: object) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _audit_value(kind: str, value: object):
    """One `old` / `new` in its public shape; a value of another type is
    null."""
    if kind == AUDIT_TEXT:
        return _audit_text(value)
    if kind == AUDIT_BOOL:
        return value if isinstance(value, bool) else None
    if kind == AUDIT_PRODUCT:
        return value if type(value) is int else None
    if not isinstance(value, dict):
        return None
    if kind == AUDIT_LOCATION:
        if type(value.get("id")) is not int:
            return None
        return {"id": value["id"], "name": _audit_text(value.get("name"))}
    if type(value.get("sds_id")) is not int or value["sds_id"] < 1:
        return None
    # Built here, so only these three keys exist; `sds_id` becomes the
    # opaque token in AuditSdsRefSchema.
    return {
        "sds_id": value["sds_id"],
        "product_name": _audit_text(value.get("product_name")),
        "supplier": _audit_text(value.get("supplier")),
    }


def public_audit_changes(object_type: object, changes: object) -> list:
    """sdsadmin's `changes` of one entry as the public list: only the
    fields in AUDIT_FIELDS for that object type, renamed, each value in
    its field's shape. Anything else is dropped."""
    fields = (
        AUDIT_FIELDS.get(object_type) if isinstance(object_type, str) else None
    )
    if not fields or not isinstance(changes, list):
        return []
    public = []
    for change in changes:
        if not isinstance(change, dict):
            continue
        name = change.get("field")
        if not isinstance(name, str) or name not in fields:
            continue
        public_name, kind = fields[name]
        public.append(
            {
                "field": public_name,
                "old": _audit_value(kind, change.get("old")),
                "new": _audit_value(kind, change.get("new")),
            }
        )
    return public


AUDIT_VALUE_DOC = (
    "Shape by `field`: text (`productName`, `supplier`, `productCode`, "
    "`sku`, `ean`, `upc`, `externalSystemId`, `externalSystemUrl`, "
    "`chemicalNameSynonyms`, `sdsRequestStatus`, `name`, `description`), "
    "boolean (`isArchived`), product id (`copiedFromProductId`, "
    "`replacedByProductId`, `replacingProductId`), location `{id, name}` "
    "(`location`, `parent`), SDS `{sdsId, productName, supplier}` (`sds`). "
    "Null when there was no value, when the product, location or SDS is "
    "one the key's user cannot see, or when the stored value cannot be "
    "read."
)
# Tried in this order: a strict scalar first, so a number is never read
# as text or a boolean, then the two objects (each refuses the other's
# keys).
AuditValue = Union[
    StrictBool,
    StrictInt,
    StrictStr,
    AuditLocationRefSchema,
    AuditSdsRefSchema,
    None,
]


class AuditChangeSchema(InvMgrSchema):
    field: str = Field(..., description="The public field name.")
    old: AuditValue = Field(None, description=AUDIT_VALUE_DOC)
    new: AuditValue = Field(None, description=AUDIT_VALUE_DOC)


class AuditEntrySchema(InvMgrSchema):
    """One change of a product or a location."""

    id: StrictStr = Field(
        ...,
        description=(
            "Entry id, unique across both object types (`product-90211`)."
        ),
    )
    occurred_at: LooseStr | None = Field(
        None,
        description=(
            "ISO 8601 UTC, e.g. `2026-03-01T12:01:00Z`; null on old entries "
            "stored without a time (listed last)."
        ),
    )
    user: UserRefSchema | None = Field(
        None,
        description=(
            "Who made the change: a user of the company, by id and name "
            "only. Null for `system` and `sds_manager`."
        ),
    )
    object_type: StrictStr = Field(..., description="`product` or `location`.")
    product_id: LooseInt | None = Field(
        None, description="Library product id; null on a location entry."
    )
    location_id: LooseInt | None = Field(
        None,
        description=(
            "The location: the product's location now, or the location "
            "the entry is about."
        ),
    )
    action: LooseStr | None = Field(
        None,
        description=(
            "Product: `create`, `request_create`, `move`, `archive`, "
            "`unarchive`, `match`, `change_sds`, `edit`. Location: "
            "`create`, `archive`, `unarchive`, `edit`. New values may "
            "appear."
        ),
    )
    changes: list[AuditChangeSchema] = Field(
        ...,
        description=(
            "The changed fields, old and new value. May be empty (a "
            "create, or a stored value that cannot be read)."
        ),
    )
    via: StrictStr = Field(
        ...,
        description=(
            "`app` (the Inventory Manager app; MCP writes show as `app` "
            "too), `inv_mgr_api` (this API; `apiKeyId` names the key), "
            "`system` (a background job) or `sds_manager` (SDS Manager "
            "staff). New values may appear."
        ),
    )
    api_key_id: LooseInt | None = Field(
        None,
        description="With `via: inv_mgr_api`: the key's id; null otherwise.",
    )

    _users = validator("user", pre=True, allow_reuse=True)(_user)


AUDIT_LOGS_EXAMPLE = {
    "items": [
        {
            "id": "product-90211",
            "occurredAt": "2026-03-01T12:01:00Z",
            "user": USER_REF_EXAMPLE,
            "objectType": "product",
            "productId": 5501,
            "locationId": 12,
            "action": "edit",
            "changes": [{"field": "sku", "old": "SKU-1", "new": "SKU-2"}],
            "via": "inv_mgr_api",
            "apiKeyId": 17,
        },
        {
            "id": "product-90188",
            "occurredAt": "2026-02-27T09:15:00Z",
            "user": USER_REF_EXAMPLE,
            "objectType": "product",
            "productId": 5501,
            "locationId": 12,
            "action": "move",
            "changes": [
                {
                    "field": "location",
                    "old": {"id": 7, "name": "Building"},
                    "new": {"id": 12, "name": "Room 1"},
                }
            ],
            "via": "app",
            "apiKeyId": None,
        },
    ],
    "totalCount": 2,
    "hasMore": False,
    "nextCursor": None,
}


# -- risk assessments and substitutions (slice 4d) ----------------------
#
# Closed schemas: every public field is declared below and anything else
# sdsadmin sends is dropped. A value of an unexpected type is null (a
# list: null; an element of the wrong type in a list: dropped), never a
# 503, so one odd stored value does not hide a whole page. Users are
# `{id, name}` only. SDS ids leave as opaque tokens (`OpaqueSdsId`),
# built only from a positive integer.


DAY = "`YYYY-MM-DD`."
INSTANT = "ISO 8601 UTC, e.g. `2026-01-01T08:00:00Z`."
RISK_LEVEL_DOC = (
    "`value` is the risk value; `level` the short label (at most two "
    "characters) the company's risk matrix in the Inventory Manager app "
    "gives it. The label's meaning is set in that matrix, not by this "
    "API. Both null when not assessed."
)


class RiskLevelSchema(InvMgrSchema):
    value: LooseInt | None = Field(None, description="The risk value.")
    level: LooseStr | None = Field(
        None, description="The matrix label of the value."
    )


class RiskPairSchema(InvMgrSchema):
    without_ppe: RiskLevelSchema | None = Field(
        None, description="Before PPE and controls. " + RISK_LEVEL_DOC
    )
    with_ppe: RiskLevelSchema | None = Field(
        None, description="With PPE and controls. " + RISK_LEVEL_DOC
    )

    _objects_only = validator(
        "without_ppe", "with_ppe", pre=True, allow_reuse=True
    )(_object)


class HighestRisksSchema(InvMgrSchema):
    """The company's highest risks for the SDS, as the app shows them."""

    health: RiskPairSchema | None
    safety: RiskPairSchema | None
    environment: RiskPairSchema | None

    _objects_only = validator(
        "health", "safety", "environment", pre=True, allow_reuse=True
    )(_object)


class RiskLocationSchema(InvMgrSchema):
    """One location where the key's user can read the assessed SDS."""

    location_id: LooseInt | None
    product_id: LooseInt | None = Field(
        None,
        description=(
            "A library product with this SDS in the location (the lowest "
            "id the key's user can read)."
        ),
    )
    safety_risk: LooseInt | None
    environment_risk: LooseInt | None
    safety_storage_risk: LooseInt | None
    environment_storage_risk: LooseInt | None


class PpeSchema(InvMgrSchema):
    """A PPE item or control chosen for a hazard, from SDS Manager's
    catalogue."""

    id: LooseInt | None
    name: LooseStr | None
    category: LooseStr | None = Field(
        None,
        description=(
            "Known values: `respirators`, `gloves`, `body_protection`, "
            "`foot_protection`, `eye_protection`, `face_protection`, "
            "`hygiene`, `storrage`, `information`, `disposal`, "
            "`ventilation`, `avoid`, `emergency_medical`, "
            "`emergency_spillage`, `emergency_file` (fire), `other`."
        ),
    )
    type: LooseStr | None = Field(
        None, description="`ppe`, `controls` or `emergency`."
    )
    code: LooseStr | None


class RiskHazardSchema(InvMgrSchema):
    description: LooseStr | None
    comment: LooseStr | None
    hazard_type: LooseStr | None = Field(
        None,
        description=(
            "Known values: `eyes`, `skin`, `oral`, `inhalation`, "
            "`environmental`, `flamable`, `explosive`, `temperature`, "
            "`presurized`."
        ),
    )
    risk_without_ppe: RiskLevelSchema | None = Field(
        None, description=RISK_LEVEL_DOC
    )
    risk_with_ppe: RiskLevelSchema | None = Field(
        None, description=RISK_LEVEL_DOC
    )
    ppe: list[PpeSchema] | None = Field(
        None, description="PPE and controls chosen for this hazard."
    )

    _objects_only = validator(
        "risk_without_ppe", "risk_with_ppe", pre=True, allow_reuse=True
    )(_object)
    _object_lists = validator("ppe", pre=True, allow_reuse=True)(_objects)


class RiskAssessmentSchema(InvMgrSchema):
    """A risk assessment of one SDS: the fields on the list."""

    id: LooseInt | None = Field(None, description="Risk assessment id.")
    sds_id: OpaqueSdsId | None = Field(
        None, description="The assessed SDS. Opaque, as on `GET /products`."
    )
    product_name: LooseStr | None = Field(
        None, description="The SDS's product name."
    )
    supplier: LooseStr | None = Field(
        None, description="The SDS's producer, else its manufacturer."
    )
    revision_date: LooseStr | None = Field(
        None, description="The SDS's revision date, " + DAY
    )
    status: LooseStr | None = Field(
        None,
        description=(
            "Known values: `draft`, `approved`, `revision_draft`, "
            "`replaced_by_newer_version`, `archived`. New values may appear."
        ),
    )
    is_not_hazardous: LooseBool | None
    locations: list[RiskLocationSchema] | None = Field(
        None,
        description=(
            "The locations where the key's user can read a product with "
            "this SDS, sorted by `locationId`. Empty for a company-level "
            "assessment."
        ),
    )
    highest_risks: HighestRisksSchema | None
    created_by: UserRefSchema | None
    created_date: LooseStr | None = Field(None, description=DAY)
    approved_by: UserRefSchema | None
    approved_date: LooseStr | None = Field(None, description=DAY)
    updated_date: LooseStr | None = Field(
        None, description="Last change, " + DAY
    )

    _sds_ids = validator("sds_id", pre=True, allow_reuse=True)(_sds_integer)
    _object_lists = validator("locations", pre=True, allow_reuse=True)(
        _objects
    )
    _objects_only = validator("highest_risks", pre=True, allow_reuse=True)(
        _object
    )
    _users = validator(
        "created_by", "approved_by", pre=True, allow_reuse=True
    )(_user)


class RiskAssessmentDetailSchema(RiskAssessmentSchema):
    """A risk assessment: the list's fields, the hazards and the texts
    taken from the SDS."""

    usage_info: LooseStr | None
    substitution: LooseStr | None
    is_based_on_measured_exposure_data: LooseBool | None
    measured_in: LooseStr | None
    measured_exposure_data: LooseNumber | None
    measured_exposure_data_with_ppe: LooseNumber | None
    oel: LooseNumber | None
    st_oel: LooseNumber | None
    duration_of_whole_workday_minutes: LooseInt | None
    duration_work_operation_sum_minutes: LooseInt | None
    duration_period_st_oel_single_operation_minutes: LooseInt | None
    classification_of_duration: LooseInt | None
    probability_of_event: LooseInt | None = Field(
        None,
        description="`1`, `2`, `4`, `6`, `8` or `10` (very unlikely "
        "to certain or imminent).",
    )
    severity_of_harm: LooseInt | None = Field(
        None,
        description="`1`, `2`, `4`, `6`, `8` or `10` (delay to multiple "
        "deaths).",
    )
    frequency: LooseInt | None = Field(
        None, description="`1` (annually) to `6` (constant or hourly)."
    )
    persons_at_risk: list[str] | None = Field(
        None,
        description=(
            "Groups, never people: `employees_in_general`, "
            "`user_of_the_substance`, `public`."
        ),
    )
    substance_forms: list[str] | None = Field(
        None,
        description=(
            "e.g. `Liquid`, `Powder`, `Gas`, `Aerosol` (the app's list of "
            "forms)."
        ),
    )
    used_for: LooseStr | None
    storage_requirements: LooseStr | None
    precautions_for_safe_handling: LooseStr | None
    restriction_on_use: LooseStr | None
    transportation_requirements: LooseStr | None
    disposal: LooseStr | None
    hazard_and_precautionary_statements: LooseStr | None
    hazards: list[RiskHazardSchema] | None

    _detail_lists = validator("hazards", pre=True, allow_reuse=True)(_objects)
    _detail_texts = validator(
        "persons_at_risk", "substance_forms", pre=True, allow_reuse=True
    )(_texts)


SUBSTITUTION_STATUS_DOC = (
    "`assessment_completed`, `in_progress`, `consult`, "
    "`substitution_completed` or `cancelled`."
)


class SubstitutionProductSchema(InvMgrSchema):
    """A library product, named as on `GET /products`."""

    id: LooseInt | None = Field(None, description="Library product id.")
    sds_id: OpaqueSdsId | None
    product_name: LooseStr | None
    supplier: LooseStr | None
    location_id: LooseInt | None
    is_archived: LooseBool | None

    _sds_ids = validator("sds_id", pre=True, allow_reuse=True)(_sds_integer)


class SubstitutionApprovalSchema(InvMgrSchema):
    """The latest approval request."""

    requested_status: LooseStr | None = Field(
        None, description="The status asked for: " + SUBSTITUTION_STATUS_DOC
    )
    decision: LooseStr | None = Field(
        None, description="`pending`, `approved`, `rejected` or `withdrawn`."
    )
    requested_by: UserRefSchema | None
    requested_at: LooseStr | None = Field(None, description=INSTANT)
    decided_by: UserRefSchema | None
    decided_at: LooseStr | None = Field(None, description=INSTANT)

    _users = validator(
        "requested_by", "decided_by", pre=True, allow_reuse=True
    )(_user)


class SubstitutionSchema(InvMgrSchema):
    """A substitution: replacing (or eliminating) a product."""

    id: LooseInt | None = Field(None, description="Substitution id.")
    status: LooseStr | None = Field(None, description=SUBSTITUTION_STATUS_DOC)
    type: LooseStr | None = Field(
        None,
        description=(
            "`elimination` (the product is removed, no replacement) or "
            "`substitution`."
        ),
    )
    substituted_product: SubstitutionProductSchema | None = Field(
        None, description="The product being replaced."
    )
    replacement_product: SubstitutionProductSchema | None = Field(
        None,
        description=(
            "The replacement; null when there is none or the key's user "
            "cannot read it."
        ),
    )
    responsible: UserRefSchema | None
    created_by: UserRefSchema | None
    approver: UserRefSchema | None
    due_date: LooseStr | None = Field(
        None, description="To be completed by, " + DAY
    )
    comment: LooseStr | None = Field(None, description="The reasoning.")
    trigger_note: LooseStr | None = Field(
        None, description="Why the substitution was started."
    )
    trigger_rules: list[str] | None = Field(
        None, description="The rules that triggered it (rule letters)."
    )
    trigger_action: LooseStr | None = Field(
        None, description="`must_assess` or `recommended`."
    )
    trigger_score: LooseNumber | None
    cancel_reason: LooseStr | None = Field(
        None, description="With `cancelled`: why."
    )
    archive_substituted_product: LooseBool | None = Field(
        None,
        description="Whether the replaced product is archived on completion.",
    )
    approval: SubstitutionApprovalSchema | None = Field(
        None, description="The latest approval request, or null."
    )
    created_at: LooseStr | None = Field(
        None, description=INSTANT + " Null on old substitutions."
    )
    updated_at: LooseStr | None = Field(
        None, description=INSTANT + " Null on old substitutions."
    )

    _objects_only = validator(
        "substituted_product",
        "replacement_product",
        "approval",
        pre=True,
        allow_reuse=True,
    )(_object)
    _users = validator(
        "responsible", "created_by", "approver", pre=True, allow_reuse=True
    )(_user)
    _rules = validator("trigger_rules", pre=True, allow_reuse=True)(_texts)


RISK_LEVEL_NONE = {"value": None, "level": None}
RISK_ASSESSMENT_EXAMPLE = {
    "id": 3101,
    "sdsId": EXAMPLE_SDS_ID,
    "productName": "Acetone",
    "supplier": "Acme Chemicals",
    "revisionDate": "2025-05-04",
    "status": "approved",
    "isNotHazardous": False,
    "locations": [
        {
            "locationId": 12,
            "productId": 5501,
            "safetyRisk": 3,
            "environmentRisk": 2,
            "safetyStorageRisk": 4,
            "environmentStorageRisk": None,
        }
    ],
    "highestRisks": {
        "health": {
            "withoutPpe": {"value": 5, "level": "H"},
            "withPpe": {"value": 2, "level": "L"},
        },
        "safety": {
            "withoutPpe": {"value": 3, "level": "M"},
            "withPpe": RISK_LEVEL_NONE,
        },
        "environment": {
            "withoutPpe": RISK_LEVEL_NONE,
            "withPpe": RISK_LEVEL_NONE,
        },
    },
    "createdBy": USER_REF_EXAMPLE,
    "createdDate": "2026-01-02",
    "approvedBy": {"id": 78, "name": "Ann Approver"},
    "approvedDate": "2026-02-03",
    "updatedDate": "2026-02-03",
}
RISK_ASSESSMENTS_EXAMPLE = {
    "items": [RISK_ASSESSMENT_EXAMPLE],
    "totalCount": 1,
    "hasMore": False,
    "nextCursor": None,
}
RISK_ASSESSMENT_DETAIL_EXAMPLE = {
    **RISK_ASSESSMENT_EXAMPLE,
    "usageInfo": "Used in a ventilated area",
    "substitution": None,
    "isBasedOnMeasuredExposureData": True,
    "measuredIn": "ppm",
    "measuredExposureData": 2,
    "measuredExposureDataWithPpe": 1,
    "oel": 10,
    "stOel": 15,
    "durationOfWholeWorkdayMinutes": 480,
    "durationWorkOperationSumMinutes": 30,
    "durationPeriodStOelSingleOperationMinutes": 10,
    "classificationOfDuration": 1,
    "probabilityOfEvent": 4,
    "severityOfHarm": 2,
    "frequency": 5,
    "personsAtRisk": ["user_of_the_substance"],
    "substanceForms": ["Liquid"],
    "usedFor": "Cleaning agent",
    "storageRequirements": "Keep container tightly closed.",
    "precautionsForSafeHandling": "Avoid contact with eyes.",
    "restrictionOnUse": None,
    "transportationRequirements": "UN1090",
    "disposal": "Dispose of as hazardous waste.",
    "hazardAndPrecautionaryStatements": "H225, H319, H336",
    "hazards": [
        {
            "hazardType": "eyes",
            "description": "Eye irritation",
            "comment": None,
            "riskWithoutPpe": {"value": 5, "level": "H"},
            "riskWithPpe": {"value": 2, "level": "L"},
            "ppe": [
                {
                    "id": 14,
                    "name": "Safety goggles",
                    "category": "eye_protection",
                    "type": "ppe",
                    "code": "EYE-1",
                }
            ],
        }
    ],
}
SUBSTITUTION_EXAMPLE = {
    "id": 401,
    "status": "consult",
    "type": "substitution",
    "substitutedProduct": {
        "id": 5501,
        "sdsId": EXAMPLE_SDS_ID,
        "productName": "Acetone",
        "supplier": "Acme Chemicals",
        "locationId": 12,
        "isArchived": False,
    },
    "replacementProduct": {
        "id": 5650,
        "sdsId": EXAMPLE_SDS_ID,
        "productName": "Ethyl lactate",
        "supplier": "Green Solvents",
        "locationId": 14,
        "isArchived": False,
    },
    "responsible": {"id": 79, "name": "Rita Responsible"},
    "createdBy": USER_REF_EXAMPLE,
    "approver": {"id": 78, "name": "Ann Approver"},
    "dueDate": "2026-06-30",
    "comment": "Less toxic option",
    "triggerNote": "Contains a CMR substance",
    "triggerRules": ["A", "C"],
    "triggerAction": "must_assess",
    "triggerScore": 87,
    "cancelReason": None,
    "archiveSubstitutedProduct": True,
    "approval": {
        "requestedStatus": "substitution_completed",
        "decision": "approved",
        "requestedBy": {"id": 79, "name": "Rita Responsible"},
        "requestedAt": "2026-03-01T09:00:00Z",
        "decidedBy": {"id": 78, "name": "Ann Approver"},
        "decidedAt": "2026-03-02T10:00:00Z",
    },
    "createdAt": "2026-02-20T08:00:00Z",
    "updatedAt": "2026-03-02T10:00:00Z",
}
SUBSTITUTIONS_EXAMPLE = {
    "items": [SUBSTITUTION_EXAMPLE],
    "totalCount": 1,
    "hasMore": False,
    "nextCursor": None,
}


class StatementSchema(InvMgrSchema):
    code: str | None
    sentence: str | None


class SectionValueSchema(InvMgrSchema):
    tag: str
    value: str | None


class SectionDataSchema(InvMgrSchema):
    section_number: int
    value: list[SectionValueSchema]


class ProductSdsSchema(InvMgrSchema):
    id: int = Field(..., description="Library product id.")
    sds_id: OpaqueSdsId
    product_name: str | None
    product_code: str | None
    supplier: str | None
    supplier_address: str | None
    supplier_phone: str | None
    supplier_email: str | None
    emergency_call_number: str | None
    revision_date: str | None = Field(None, description="`YYYY-MM-DD`.")
    language: str | None
    cas_number: list[str]
    ec_number: list[str]
    signal_word: str | None
    intended_use: list[str]
    hazard_statements: list[StatementSchema]
    precautionary_statements: list[StatementSchema]
    pictograms: list[str]
    pdf_md5: str | None
    section_data: list[SectionDataSchema] = Field(
        ..., description="Sections 2 to 16. Section 1 is the top level."
    )
    regulation_area: list[str]
    classification: list[str]
    conform_regulations: list[str]
    address: str | None
    download_link: str | None = Field(
        ...,
        description=(
            "Short-lived link to the PDF, for this key only. Send the key "
            "header when you open it."
        ),
    )


PRODUCT_SDS_EXAMPLE = [
    {
        "id": 5501,
        "sdsId": EXAMPLE_SDS_ID,
        "productName": "Acetone",
        "productCode": "A-100",
        "supplier": "Acme Chemicals",
        "supplierAddress": "Street 1, 0150 Oslo, Norway",
        "supplierPhone": "+47 1",
        "supplierEmail": "sds@example.test",
        "emergencyCallNumber": "113",
        "revisionDate": "2026-01-01",
        "language": "no",
        "casNumber": ["67-64-1"],
        "ecNumber": ["200-662-2"],
        "signalWord": "Danger",
        "intendedUse": ["Solvent"],
        "hazardStatements": [
            {"code": "H225", "sentence": "Highly flammable liquid and vapour."}
        ],
        "precautionaryStatements": [
            {"code": "P210", "sentence": "Keep away from heat."}
        ],
        "pictograms": ["GHS02", "GHS07"],
        "pdfMd5": "9e107d9d372bb6826bd81d3542a419d6",
        "sectionData": [
            {
                "sectionNumber": 2,
                "value": [{"tag": "hazard_text", "value": "Highly flammable"}],
            },
            {"sectionNumber": 3, "value": []},
        ],
        "regulationArea": ["Europe"],
        "classification": ["CLP"],
        "conformRegulations": ["REACH"],
        "address": "Street 1, 0150 Oslo, Norway",
        "downloadLink": (
            "https://api.sdsmanager.com/inv-mgr/v1/files/<token>"
        ),
    }
]
