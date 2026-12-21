import hashlib
import logging
import math
import time
from typing import Any, Callable, Optional
from urllib.parse import quote

from fastapi import Request
from limits import RateLimitItem
from limits import parse as parse_limit
from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette import status

from app.core.config import settings
from app.exceptions.inv_mgr import (
    FAILED_KEY_MESSAGES,
    RATE_LIMITED,
    REFUSED_KEY_MESSAGES,
    UNAVAILABLE,
    UPSTREAM_TIMEOUT,
    InvMgrAPIError,
)

logger = logging.getLogger(__name__)

INV_MGR_PATH_PREFIX = "/inv-mgr/"
INV_MGR_KEY_HEADER = "X-INV-MGR-API-KEY"
INV_MGR_FAILED_KEY_SCOPE = "inv-mgr-failed-key"


def is_inv_mgr_path(request: Request) -> bool:
    return request.scope.get("path", "").startswith(INV_MGR_PATH_PREFIX)


class CustomLimiter(Limiter):
    def _check_request_limit(
        self,
        request: Request,
        endpoint_func: Optional[Callable[..., Any]],
        in_middleware: bool = True,
    ) -> None:
        if request.headers.get("X-SDS-SEARCH-ACCESS-API-KEY"):
            request.state.view_rate_limit = 1
            return
        # INV MGR API: sdsadmin limits keyed calls per key and customer;
        # failed keys are limited per IP below. Only on /inv-mgr/, so the
        # header never lifts the /sds limits.
        if is_inv_mgr_path(request) and request.headers.get(
            INV_MGR_KEY_HEADER
        ):
            request.state.view_rate_limit = 1
            return
        return super()._check_request_limit(
            request, endpoint_func, in_middleware
        )


def get_real_ip(request: Request) -> str:
    real_ip = request.headers.get(
        "x-real-ip", request.headers.get("x-remote_addr")
    )
    # print(f"Real IP: {real_ip}")
    return real_ip


if settings.REDIS_HOST and settings.REDIS_PORT and settings.REDIS_DB:
    redis_url = (
        f"redis://:{quote(settings.REDIS_PASSWORD, '')}@{settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}"
        if settings.REDIS_PASSWORD
        else f"redis://{settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}"
    )
    limiter = CustomLimiter(key_func=get_real_ip, storage_uri=redis_url)
else:
    limiter = CustomLimiter(key_func=get_real_ip)


def _client_ip(request: Request) -> str:
    return get_real_ip(request) or get_remote_address(request)


# --- INV MGR API failed-key limit (DIMA-11408) -------------------------
#
# Counters in the slowapi store (memory or Redis), each a fixed window of
# INV_MGR_FAILED_KEY_RATE_LIMIT, used only through `Storage.incr`, `get`,
# `get_expiry` and `clear`, which both stores have:
#   ip:<ip>             401 KEY_MISSING / KEY_INVALID answers per client IP
#   key:<ip>:<digest>   auth-stage 403s per client IP + SHA-256 of the key
#   pending:<ip>        calls from that IP now waiting for upstream with a
#                       key that has not worked yet
#   good:<digest>       set while the key has recently worked
# A call reaches upstream only while counted failures plus pending calls
# stay within the limit; a call over the bound is refused at once (429,
# Retry-After 1). A key that has worked skips `pending`, so only real
# failures use up the budget.
#
# Operators: with more than one worker or instance, configure REDIS_* so
# every worker shares one store; watch for the "failed-key counter store
# error" log line. The client address is `get_real_ip`, so the proxy in
# front of the gateway must set that header to the client's address.

# Upstream answers that do not prove the key works. UPSTREAM_TIMEOUT is
# the gateway's own timeout here; sdsadmin's fetch timeout is raised after
# the key check and settles as a working key (`key_accepted`).
_UNPROVEN = frozenset({UNAVAILABLE, RATE_LIMITED, UPSTREAM_TIMEOUT})


def failed_key_limit() -> RateLimitItem:
    return parse_limit(settings.INV_MGR_FAILED_KEY_RATE_LIMIT)


def counter_key(item: RateLimitItem, kind: str, *parts: str) -> str:
    return item.key_for(INV_MGR_FAILED_KEY_SCOPE, kind, *parts)


def key_digest(api_key: str) -> str:
    """What the store holds instead of a key: never the key itself."""
    return hashlib.sha256(api_key.encode()).hexdigest()


def observe_invalid_add_token() -> None:
    """Count malformed add tokens rejected before upstream authentication."""
    try:
        day = int(time.time() // 86400)
        count = limiter.limiter.storage.incr(
            f"inv-mgr:invalid-add-token:{day}", 86400
        )
        if count == settings.INV_MGR_INVALID_ADD_TOKEN_ALERT_THRESHOLD:
            logger.warning("INV MGR API: %s invalid by-sds-id tokens today", count)
    except Exception:
        logger.warning("INV MGR API: invalid-token counter unavailable")


def give_back(storage, key: str, item: RateLimitItem) -> None:
    """Takes one off a counter. The Redis store has no `decr`, so this is
    `incr` by -1. If the window ran out meanwhile the counter starts again
    below zero; it is put back to zero so no budget is gained."""
    value = storage.incr(key, item.get_expiry(), amount=-1)
    if value < 0:
        storage.incr(key, item.get_expiry(), amount=-value)


class _StoreDown(Exception):
    pass


def _store(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except Exception as exc:
        # Never the key or the address.
        logger.error(
            "INV MGR API: failed-key counter store error (%s)",
            type(exc).__name__,
        )
        raise _StoreDown() from exc


class FailedKeyGuard:
    """The failed-key limit for one /inv-mgr/ call: `check` and `admit`
    before upstream, `settle` with the outcome, `release` at the end."""

    def __init__(self, request: Request, api_key: str | None):
        self._enabled = limiter.enabled
        self._item = failed_key_limit()
        ip = _client_ip(request)
        digest = key_digest(api_key) if api_key else None
        self._keys = {
            "ip": counter_key(self._item, "ip", ip),
            "pending": counter_key(self._item, "pending", ip),
        }
        if digest:
            self._keys["key"] = counter_key(self._item, "key", ip, digest)
            self._keys["good"] = counter_key(self._item, "good", digest)
        self._pending = False
        self._known_good = False

    @property
    def _storage(self):
        return limiter.limiter.storage

    def _refusal(self, kind: str, limit: str) -> InvMgrAPIError:
        try:
            reset_at = _store(self._storage.get_expiry, self._keys[kind])
            retry_after = max(1, math.ceil(reset_at - time.time()))
        except _StoreDown:
            retry_after = 1
        return InvMgrAPIError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            RATE_LIMITED,
            {"limit": limit},
            retry_after=str(retry_after),
        )

    def _failures(self) -> int:
        """Counted failures; raises 429 when over the limit."""
        ip_failed = _store(self._storage.get, self._keys["ip"])
        if ip_failed >= self._item.amount:
            raise self._refusal("ip", "failed_key_ip")
        if "key" not in self._keys:
            return ip_failed
        key_failed = _store(self._storage.get, self._keys["key"])
        if key_failed >= self._item.amount:
            raise self._refusal("key", "failed_key")
        return max(ip_failed, key_failed)

    def check(self) -> None:
        """429 when the IP, or the IP with this key, is over the limit."""
        if not self._enabled:
            return
        try:
            self._failures()
        except _StoreDown:
            pass

    @property
    def unproven(self) -> bool:
        """True while this call holds a pending slot: the counters are on
        and the key has not worked within the window (`good:<digest>`
        unset). Over once the outcome is settled."""
        return self._pending

    def admit(self) -> None:
        """Before calling upstream with a key that has not recently
        worked: reserve a pending slot, or refuse at once (429,
        Retry-After 1) when counted failures plus pending calls would
        pass the limit."""
        if not self._enabled or "good" not in self._keys:
            return
        storage, item = self._storage, self._item
        pending_key = self._keys["pending"]
        try:
            failed = self._failures()
            if _store(storage.get, self._keys["good"]) > 0:
                self._known_good = True
                return
            pending = _store(
                storage.incr, pending_key, item.get_expiry(), amount=1
            )
            if failed + pending <= item.amount:
                self._pending = True
                return
            _store(give_back, storage, pending_key, item)
        except _StoreDown:
            return
        raise InvMgrAPIError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            RATE_LIMITED,
            {"limit": "failed_key_ip"},
            retry_after="1",
        )

    def settle(self, message: str | None) -> None:
        """Counts the outcome of the key check: `message` is the public
        error code, or None when upstream answered with success. The
        failure is counted before the pending slot is given back, so the
        two never undercount together."""
        if not self._enabled:
            return
        storage, item = self._storage, self._item
        try:
            if message in FAILED_KEY_MESSAGES:
                self._count_failure("ip")
            elif message in REFUSED_KEY_MESSAGES and "key" in self._keys:
                self._count_failure("key")
            elif message not in _UNPROVEN and not self._known_good:
                if "good" in self._keys:
                    _store(
                        storage.incr,
                        self._keys["good"],
                        item.get_expiry(),
                        amount=1,
                    )
                    self._known_good = True
        except _StoreDown:
            pass
        self.release()

    def _count_failure(self, kind: str) -> None:
        storage = self._storage
        _store(storage.incr, self._keys[kind], self._item.get_expiry())
        if "good" in self._keys:
            _store(storage.clear, self._keys["good"])
        self._known_good = False

    def release(self) -> None:
        """Gives back the pending slot, once. Safe to call again."""
        if not self._pending:
            return
        self._pending = False
        try:
            _store(give_back, self._storage, self._keys["pending"], self._item)
        except _StoreDown:
            pass
