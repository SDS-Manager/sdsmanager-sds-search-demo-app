"""INV MGR API errors (DIMA-11408).

Every error on `/inv-mgr/*` is `{"message": "<CODE>", "details": {...}}`.
sdsadmin answers `{success, error_code, error_message, not_show_snackbar,
**extra}`; `error_from_upstream` turns that into the public code with one
table, `UPSTREAM_ERRORS`. To support a new upstream code, add one row.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Callable

from starlette import status

from app.core.config import settings
from app.exceptions.sds_api import SDSAPIInternalError
from app.utils import encrypt_number

logger = logging.getLogger(__name__)

KEY_MISSING = "KEY_MISSING"
KEY_INVALID = "KEY_INVALID"
PERSONAL_KEY_REQUIRED = "PERSONAL_KEY_REQUIRED"
KEY_INACTIVE = "KEY_INACTIVE"
PLAN_REQUIRED = "PLAN_REQUIRED"
FORBIDDEN = "FORBIDDEN"
SCOPE_REQUIRED = "SCOPE_REQUIRED"
RATE_LIMITED = "RATE_LIMITED"
UNAVAILABLE = "UNAVAILABLE"
ID_NOT_FOUND = "ID_NOT_FOUND"
# A path under /inv-mgr/ that matches no route (gateway side).
NOT_FOUND = "NOT_FOUND"
INVALID_REQUEST = "INVALID_REQUEST"
IDS_MISSING = "IDS_MISSING"
LIMIT_TOO_HIGH = "LIMIT_TOO_HIGH"
# Write routes (slice 3a).
PLAN_LIMIT_REACHED = "PLAN_LIMIT_REACHED"
ALREADY_IN_LOCATION = "ALREADY_IN_LOCATION"
PRODUCT_ARCHIVED = "PRODUCT_ARCHIVED"
# Add by SDS id, use or dismiss the newer SDS (slice 3b, part 1).
QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
CANDIDATE_CHANGED = "CANDIDATE_CHANGED"
# Add by URL (slice 3b, part 2): the URL, or the gateway's wait for the
# fetch, ran out of time. Nothing was added; retry later. Also an answer
# lost after a write that a second call would do twice was sent (POST
# sds-requests, POST product-lists, POST products/by-pdf): it may have
# been done, so the client looks for the record before sending again.
UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"
# Global search (slice 3c): the company's monthly search balance is spent.
# Not the 30-day add cap (QUOTA_EXCEEDED). Do not retry before resetsAt.
SEARCH_QUOTA_EXCEEDED = "SEARCH_QUOTA_EXCEEDED"
# Match an SDS request (slice 4b): the request is not open any more;
# `details.state` says why.
SDS_REQUEST_NOT_OPEN = "SDS_REQUEST_NOT_OPEN"
# Upload a product list (slice 4e): an earlier upload of the company is
# still being processed; `details.productListId` names it (null when
# another call is still storing its list). One upload at a time.
PRODUCT_LIST_IN_PROGRESS = "PRODUCT_LIST_IN_PROGRESS"

# Answers that count against the failed-key limit per client IP.
FAILED_KEY_MESSAGES = frozenset({KEY_MISSING, KEY_INVALID})
# Keys upstream refuses at the authentication stage with 403. They count
# per client IP + key digest, so one dead key does not lock out other
# keys behind the same address. SCOPE_REQUIRED and FORBIDDEN are
# authenticated calls (the backend limits them per key): not counted.
REFUSED_KEY_MESSAGES = frozenset(
    {PERSONAL_KEY_REQUIRED, KEY_INACTIVE, PLAN_REQUIRED}
)

# `details.reason` values sdsadmin may send with INV_MGR_API_KEY_INACTIVE.
# Anything else (and sdsadmin's free-text `suspended_reason`) is dropped.
KEY_INACTIVE_REASONS = frozenset({"suspended", "user_removed", "user_moved"})

# `details.reason` values sdsadmin may send with INV_MGR_API_INVALID_REQUEST
# (snake_case, as the KEY_INACTIVE reasons): the file and URL refusals of
# the add routes (inv_mgr_api/upload_views.py) and the `ean` / `upc` rule
# of PATCH products (write_views.check_sds_record_fields), and `html` (a
# `<` or `>` in a text field of POST sds-requests or of a POST
# product-lists row). Anything else is dropped.
INVALID_REQUEST_REASONS = frozenset(
    {
        "not_a_pdf",
        "too_large",
        "too_many_pages",
        "url_not_allowed",
        "fetch_failed",
        "shared_sds",
        "no_sds",
        "html",
    }
)

# `details.state` values of SDS_REQUEST_NOT_OPEN. Anything else is null.
SDS_REQUEST_STATES = frozenset({"matched", "closed", "pending"})

# `details.limit` values of sdsadmin's INV_MGR_API_RATE_LIMITED: its rate
# windows and in-flight caps (inv_mgr_api/throttling.py). Anything else
# is left out.
RATE_LIMIT_NAMES = frozenset(
    {
        "global",
        "key_minute",
        "customer_minute",
        "customer_day",
        "heavy",
        "search_minute",
        "concurrent",
    }
)


class InvMgrAPIError(Exception):
    """A public INV MGR API error. Rendered by the app-level handler."""

    def __init__(
        self,
        status_code: int,
        message: str,
        details: dict | None = None,
        retry_after: str | None = None,
        key_accepted: bool = False,
        key_unproven: bool = False,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.details = details or {}
        self.retry_after = retry_after
        # Upstream accepted the key and refused the call later (e.g. the
        # plan lacks a feature): not a failed key, whatever the message.
        self.key_accepted = key_accepted
        # Upstream refused the call without saying why (a 4xx with no
        # error_code, e.g. from the edge): neither a failed key nor a
        # working one.
        self.key_unproven = key_unproven


def to_camel(name: str) -> str:
    """snake_case to the public camelCase (`location_id` -> `locationId`)."""
    first, *rest = name.split("_")
    return first + "".join(word.capitalize() for word in rest)


def _no_details(body: dict) -> dict:
    return {}


def _fixed(**details) -> Callable[[dict], dict]:
    return lambda body: dict(details)


# A scope name (`product:write`, `risk_assessments:read`).
SCOPE_NAME = re.compile(r"[a-z_]{1,40}:[a-z_]{1,20}")
# An ISO 8601 date or UTC date-time, as sdsadmin sends `resets_at`.
TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?"
    r"(Z|[+-][0-9]{2}:[0-9]{2})?)?"
)
# `Retry-After` in seconds; a longer wait is answered as this one (the
# longest backend window is a day).
RETRY_AFTER = re.compile(r"[0-9]{1,10}")
MAX_RETRY_AFTER = 24 * 60 * 60


def _required_scope(body: dict) -> dict:
    """The scope the call needs, when it is shaped like a scope name; any
    other value is left out."""
    value = body.get("required_scope")
    known = isinstance(value, str) and SCOPE_NAME.fullmatch(value)
    return {"requiredScope": value} if known else {}


def _timestamp(value: object) -> str | None:
    """A date or date-time as sent, or None for anything else."""
    if isinstance(value, str) and TIMESTAMP.fullmatch(value):
        return value
    return None


def _retry_after(value: str | None) -> str | None:
    """A `Retry-After` of whole seconds, at most MAX_RETRY_AFTER; None for
    anything else (an HTTP date included)."""
    if value is None or not RETRY_AFTER.fullmatch(value):
        return None
    return str(min(int(value), MAX_RETRY_AFTER))


def _rate_limit(body: dict) -> dict:
    """The limit that refused the call, when it is one sdsadmin has."""
    value = body.get("limit")
    known = isinstance(value, str) and value in RATE_LIMIT_NAMES
    return {"limit": value} if known else {}


# Upstream field names whose public name is not their camelCase.
PUBLIC_FIELD_NAMES = {
    # A row of POST product-lists (slice 4e), as `casNumber` elsewhere.
    "cas_no": "casNumber",
}


def _public_field(body: dict) -> dict:
    """`details.field` always names the public parameter: sdsadmin says
    `location_id`, the caller sent `locationId`."""
    value = body.get("field")
    if not isinstance(value, str) or not value:
        return {}
    return {"field": PUBLIC_FIELD_NAMES.get(value) or to_camel(value)}


def _field_and_reason(body: dict) -> dict:
    """`field` as the public name, a known `reason` as sent, and `row`
    (the 0-based index of a product-list row, slice 4e) when it is an
    integer >= 0."""
    details = _public_field(body)
    reason = body.get("reason")
    if isinstance(reason, str) and reason in INVALID_REQUEST_REASONS:
        details["reason"] = reason
    row = body.get("row")
    if type(row) is int and row >= 0:
        details["row"] = row
    return details


def _field_and_max(body: dict) -> dict:
    """`field` as the public name, and `max` when it is an integer >= 0
    (never a boolean)."""
    details = _public_field(body)
    value = body.get("max")
    if type(value) is int and value >= 0:
        details["max"] = value
    return details


def _inactive_reason(body: dict) -> dict:
    reason = body.get("reason")
    known = isinstance(reason, str) and reason in KEY_INACTIVE_REASONS
    return {"reason": reason} if known else {}


def _ids(body: dict) -> dict:
    """The integer ids (and non-empty string ids, e.g. an upload id) of
    the list sent; any other element (a boolean, an object) is dropped,
    and so is an empty result."""
    ids = body.get("ids")
    if not isinstance(ids, list):
        return {}
    kept = [
        value
        for value in ids
        if type(value) is int or (isinstance(value, str) and value)
    ]
    return {"ids": kept} if kept else {}


def _resets_at(body: dict) -> dict:
    """When the shared 30-day add cap frees a slot (ISO 8601 UTC), or
    null when it never will."""
    return {"resetsAt": _timestamp(body.get("resets_at"))}


def _search_quota(body: dict) -> dict:
    """The spent monthly search balance: when it resets (ISO 8601 UTC)
    and the month's ceiling, each null when not sent as expected."""

    def count(name: str) -> int | None:
        value = body.get(name)
        return value if type(value) is int else None

    return {
        "resetsAt": _timestamp(body.get("resets_at")),
        "limit": count("limit"),
    }


def _request_state(body: dict) -> dict:
    """Why an SDS request is not open: `matched`, `closed` or `pending`;
    null for anything else."""
    value = body.get("state")
    known = isinstance(value, str) and value in SDS_REQUEST_STATES
    return {"state": value if known else None}


def _product_list_id(body: dict) -> dict:
    """The product list still in progress: its id when it is a positive
    integer, else null."""
    value = body.get("product_list_id")
    known = type(value) is int and value > 0
    return {"productListId": value if known else None}


def opaque_sds_id(value: object) -> str | None:
    """An upstream SDS id as the public opaque token; anything that is not
    a positive integer is null. A raw SDS integer never reaches a
    client."""
    if type(value) is not int or value < 1:
        return None
    try:
        return encrypt_number(value, settings.SECRET_KEY).decode()
    except SDSAPIInternalError:
        return None


def _newer_sds_id(body: dict) -> dict:
    """The product's newer SDS now: an opaque token, or null."""
    return {"newerSdsId": opaque_sds_id(body.get("newer_sds_id"))}


@dataclass(frozen=True)
class ErrorRule:
    status_code: int
    message: str
    details: Callable[[dict], dict] = field(default=_no_details)
    # Our own fault, not the caller's: logged at error level (code only).
    alert: bool = False
    # Raised after upstream accepted the key: never a failed key.
    key_accepted: bool = False


_KEY_INACTIVE = status.HTTP_403_FORBIDDEN, KEY_INACTIVE
_PLAN_REQUIRED = ErrorRule(status.HTTP_403_FORBIDDEN, PLAN_REQUIRED)
_FORBIDDEN = ErrorRule(status.HTTP_403_FORBIDDEN, FORBIDDEN)
_INVALID_REQUEST = ErrorRule(
    status.HTTP_400_BAD_REQUEST, INVALID_REQUEST, _public_field
)
_UNAVAILABLE = ErrorRule(status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE)
_ID_NOT_FOUND = ErrorRule(status.HTTP_404_NOT_FOUND, ID_NOT_FOUND, _ids)
# A location's new parent is refused: the public name is always parentId.
_INVALID_PARENT = ErrorRule(
    status.HTTP_400_BAD_REQUEST, INVALID_REQUEST, _fixed(field="parentId")
)

# upstream error_code -> public status, message and details.
UPSTREAM_ERRORS: dict[str, ErrorRule] = {
    "INV_MGR_API_KEY_MISSING": ErrorRule(
        status.HTTP_401_UNAUTHORIZED, KEY_MISSING
    ),
    "INV_MGR_API_KEY_INVALID": ErrorRule(
        status.HTTP_401_UNAUTHORIZED, KEY_INVALID
    ),
    "INV_MGR_API_PERSONAL_KEY_REQUIRED": ErrorRule(
        status.HTTP_403_FORBIDDEN, PERSONAL_KEY_REQUIRED
    ),
    "INV_MGR_API_KEY_INACTIVE": ErrorRule(*_KEY_INACTIVE, _inactive_reason),
    # sdsadmin answers 400 for an inactive user (check_mcp_access).
    "AUTHENTICATION_AUTH_IS_NOT_ACTIVE_BAD_REQUEST": ErrorRule(
        *_KEY_INACTIVE, _fixed(reason="user_deactivated")
    ),
    "ACCOUNT_DEACTIVATED": ErrorRule(
        *_KEY_INACTIVE, _fixed(reason="company_deactivated")
    ),
    "API_KEY_NOT_ACTIVE": ErrorRule(
        *_KEY_INACTIVE, _fixed(reason="access_switched_off")
    ),
    "MCP_TRIAL_NOT_INCLUDED": _PLAN_REQUIRED,
    "SUBSCRIPTION_ACCESS_MCP_CHAT_AGENT_NOT_PERMISSION": _PLAN_REQUIRED,
    "INV_MGR_API_SUBSCRIPTION_REQUIRED": _PLAN_REQUIRED,
    "MCP_ROLE_NOT_PERMITTED": _FORBIDDEN,
    "INV_MGR_API_RC_RESTRICTED": _FORBIDDEN,
    "DEFAULT_NOT_PERMISSION": _FORBIDDEN,
    "INV_MGR_API_SCOPE_REQUIRED": ErrorRule(
        status.HTTP_403_FORBIDDEN,
        SCOPE_REQUIRED,
        _required_scope,
    ),
    "INV_MGR_API_RATE_LIMITED": ErrorRule(
        status.HTTP_429_TOO_MANY_REQUESTS,
        RATE_LIMITED,
        _rate_limit,
    ),
    "INV_MGR_API_RATE_LIMIT_UNAVAILABLE": ErrorRule(
        status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE
    ),
    "DEFAULT_NOT_FOUND": _ID_NOT_FOUND,
    # sdsadmin refused the gateway's SDS-GATEWAY-AUTH secret: missing or
    # wrong SDS_GATEWAY_SECRET here. Not the customer's fault.
    "INV_MGR_API_GATEWAY_REQUIRED": ErrorRule(
        status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE, alert=True
    ),
    "INV_MGR_API_NOT_FOUND": _ID_NOT_FOUND,
    "INV_MGR_API_IDS_MISSING": ErrorRule(
        status.HTTP_400_BAD_REQUEST, IDS_MISSING
    ),
    "INV_MGR_API_LIMIT_TOO_HIGH": ErrorRule(
        status.HTTP_400_BAD_REQUEST, LIMIT_TOO_HIGH, _field_and_max
    ),
    # `reason` on the add routes' file and URL refusals and on `ean` /
    # `upc` of a shared SDS; `row` on a product-list row (slice 4e).
    "INV_MGR_API_INVALID_REQUEST": ErrorRule(
        status.HTTP_400_BAD_REQUEST, INVALID_REQUEST, _field_and_reason
    ),
    "VALIDATION_ERROR": _INVALID_REQUEST,
    "DEFAULT_BAD_REQUEST": _INVALID_REQUEST,
    # 503 or 504 upstream; Retry-After passes when sent (`_retry_after`).
    "DATABASE_UNAVAILABLE": _UNAVAILABLE,
    "INV_MGR_API_FILE_UNAVAILABLE": _UNAVAILABLE,
    # Write routes (slice 3a).
    "SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS": ErrorRule(
        status.HTTP_409_CONFLICT, PLAN_LIMIT_REACHED
    ),
    "INVENTORY_LOCATION_SDS_HAS_ALREADY": ErrorRule(
        status.HTTP_409_CONFLICT, ALREADY_IN_LOCATION
    ),
    "INVENTORY_SUBSTANCE_CANNOT_ACCESS_ARCHIVED": ErrorRule(
        status.HTTP_409_CONFLICT, PRODUCT_ARCHIVED
    ),
    "INVENTORY_DEPARTMENT_CREATE_DEPARTMENT_PARENT_FORBIDDEN": _FORBIDDEN,
    "INVENTORY_INVALID_PARENT_LOCATION": _INVALID_PARENT,
    "LOCATION_MAX_DEPTH_EXCEEDED": _INVALID_PARENT,
    # The customer requires External System Id / Url and the body clears
    # one. sdsadmin sends no `field` today; passed when it does.
    "INVENTORY_SUBSTANCE_EDIT_NEW_VALUE_CANT_NOT_EMPTY_REQUEST": (
        _INVALID_REQUEST
    ),
    # The customer's add lock is busy (copy, restore); Retry-After passes.
    "MCP_ADD_SDS_BUSY": _UNAVAILABLE,
    # Raised by the app serializers move, copy and restore reuse, for
    # products the INV MGR reads never return (no linked SDS, an archived
    # location, a closed SDS request): answered like an unreadable id.
    "INVENTORY_SUBSTANCE_MATCH_SDS_NOT_FOUND": _ID_NOT_FOUND,
    "INVENTORY_CANNOT_UNARCHIVE_IF_LOCATION_IS_ARCHIVED": _ID_NOT_FOUND,
    "INVENTORY_SUBSTANCE_AUTO_CLOSED_USE_REOPEN": ErrorRule(
        status.HTTP_400_BAD_REQUEST, INVALID_REQUEST
    ),
    # Add by SDS id, use or dismiss the newer SDS (slice 3b, part 1).
    # The 30-day add cap shared with the MCP API (403 upstream).
    "MCP_ADD_SDS_LIMIT_EXCEEDED": ErrorRule(
        status.HTTP_409_CONFLICT, QUOTA_EXCEEDED, _resets_at
    ),
    # `newer_sds_id` is the integer upstream: sent as a token or null.
    "INV_MGR_API_CANDIDATE_CHANGED": ErrorRule(
        status.HTTP_409_CONFLICT, CANDIDATE_CHANGED, _newer_sds_id
    ),
    # The plan lacks newer-version data. Raised after the key check, so
    # it never counts as a refused key as the auth-stage PLAN_REQUIRED
    # rows do.
    "INVENTORY_NEWER_VERSION_NOT_IN_PLAN": ErrorRule(
        status.HTTP_403_FORBIDDEN, PLAN_REQUIRED, key_accepted=True
    ),
    # The MCP add serializer's own SDS lookup (by-sds-id), after the
    # route's: only an SDS deleted in between. Answered like an unknown
    # SDS.
    "INVENTORY_SDS_PDF_NOT_FOUND": _ID_NOT_FOUND,
    # Add by URL or PDF (slice 3b, part 2).
    # The URL did not answer within sdsadmin's download deadline (504
    # upstream). Raised after the key check.
    "INV_MGR_API_URL_FETCH_TIMEOUT": ErrorRule(
        status.HTTP_504_GATEWAY_TIMEOUT, UPSTREAM_TIMEOUT, key_accepted=True
    ),
    # The upload pipeline's own checks (start_sds_binder), after the
    # route's: reached only when the role or the plan changed in between.
    "INVENTORY_LOCATION_ADMIN_ROLE_BAD_REQUEST": _FORBIDDEN,
    "INVENTORY_LOCATION_BINDER_SDS_PACKAGE_LIMIT": ErrorRule(
        status.HTTP_409_CONFLICT, PLAN_LIMIT_REACHED
    ),
    # Global search (slice 3c). Both are raised after the key check, so
    # neither counts as a refused key. The search burst is the
    # INV_MGR_API_RATE_LIMITED row (`limit: "search_minute"`).
    "INV_MGR_API_SEARCH_QUOTA_EXCEEDED": ErrorRule(
        status.HTTP_409_CONFLICT,
        SEARCH_QUOTA_EXCEEDED,
        _search_quota,
        key_accepted=True,
    ),
    # The search backend failed; the search was not counted. Retry-After
    # passes when sent.
    "INV_MGR_API_SEARCH_UNAVAILABLE": ErrorRule(
        status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE, key_accepted=True
    ),
    # SDS request writes (slice 4b). Both are business refusals raised
    # after the key check: never a failed key.
    # The plan's limit on the number of SDS requests (400 upstream),
    # answered like the plan's limit on products.
    "SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS_REQUEST": ErrorRule(
        status.HTTP_409_CONFLICT, PLAN_LIMIT_REACHED, key_accepted=True
    ),
    "INV_MGR_API_SDS_REQUEST_NOT_OPEN": ErrorRule(
        status.HTTP_409_CONFLICT,
        SDS_REQUEST_NOT_OPEN,
        _request_state,
        key_accepted=True,
    ),
    # Product-list upload (slice 4e): one upload at a time per company.
    # A business refusal after the key check: never a failed key.
    "INV_MGR_API_PRODUCT_LIST_IN_PROGRESS": ErrorRule(
        status.HTTP_409_CONFLICT,
        PRODUCT_LIST_IN_PROGRESS,
        _product_list_id,
        key_accepted=True,
    ),
}

# Fallbacks by upstream status, for codes not in UPSTREAM_ERRORS.
_STATUS_FALLBACKS: dict[int, ErrorRule] = {
    status.HTTP_400_BAD_REQUEST: _INVALID_REQUEST,
    # Counted as a failed key, like a known 401.
    status.HTTP_401_UNAUTHORIZED: ErrorRule(
        status.HTTP_401_UNAUTHORIZED, KEY_INVALID
    ),
    status.HTTP_403_FORBIDDEN: _FORBIDDEN,
    status.HTTP_404_NOT_FOUND: _ID_NOT_FOUND,
    # DRF's answer to a body that is not JSON. The gateway always sends
    # JSON, so this is a gateway or edge fault seen as a bad body.
    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: ErrorRule(
        status.HTTP_400_BAD_REQUEST, INVALID_REQUEST, _fixed(field="body")
    ),
    status.HTTP_429_TOO_MANY_REQUESTS: ErrorRule(
        status.HTTP_429_TOO_MANY_REQUESTS, RATE_LIMITED
    ),
}


def unavailable(retry_after: str | None = None) -> InvMgrAPIError:
    return InvMgrAPIError(
        status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE, {}, retry_after
    )


def upstream_timeout() -> InvMgrAPIError:
    """The gateway gave up waiting on a route with its own, longer
    timeout (add by URL): answered as sdsadmin's fetch timeout. Also an
    answer lost after a write that is not safe to repeat was sent (read
    timeout, read error, connection closed): the outcome is unknown,
    unlike 503 UNAVAILABLE (nothing was done)."""
    return InvMgrAPIError(status.HTTP_504_GATEWAY_TIMEOUT, UPSTREAM_TIMEOUT)


def _rule_for(status_code: int, error_code: str | None) -> ErrorRule:
    rule = UPSTREAM_ERRORS.get(error_code) if error_code else None
    if rule is not None:
        return rule
    if error_code:
        # A missing row in UPSTREAM_ERRORS. Code only, never the body.
        logger.warning(
            "INV MGR API: unmapped upstream error_code %s (status %s)",
            error_code,
            status_code,
        )
    if status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
        return _UNAVAILABLE
    fallback = _STATUS_FALLBACKS.get(status_code)
    if fallback is not None:
        return fallback
    return ErrorRule(status_code, INVALID_REQUEST)


def error_from_upstream(
    status_code: int, body: object, retry_after: str | None
) -> InvMgrAPIError:
    """The public error for an upstream answer with status >= 400. Only
    whitelisted fields of the body reach the caller."""
    body = body if isinstance(body, dict) else {}
    error_code = body.get("error_code")
    if not isinstance(error_code, str):
        error_code = None
    rule = _rule_for(status_code, error_code)
    if rule.alert:
        logger.error(
            "INV MGR API: upstream refused the gateway with %s; check "
            "SDS_GATEWAY_SECRET",
            error_code,
        )
    passes_retry_after = rule.message in (RATE_LIMITED, UNAVAILABLE)
    return InvMgrAPIError(
        rule.status_code,
        rule.message,
        rule.details(body),
        _retry_after(retry_after) if passes_retry_after else None,
        key_accepted=rule.key_accepted,
        key_unproven=_key_unproven(status_code, error_code),
    )


def _key_unproven(status_code: int, error_code: str | None) -> bool:
    """A 4xx without an error_code may come from the edge before sdsadmin
    checked the key (a 413, an unmapped 400): it proves nothing about the
    key. A 401 still counts as a failed key and a 404 is an unknown id,
    as before."""
    return (
        error_code is None
        and status.HTTP_400_BAD_REQUEST
        <= status_code
        < status.HTTP_500_INTERNAL_SERVER_ERROR
        and status_code
        not in (status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND)
    )
