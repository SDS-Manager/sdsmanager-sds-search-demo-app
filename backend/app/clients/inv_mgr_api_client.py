"""HTTP client for sdsadmin's INV MGR API (DIMA-11408).

One shared `httpx.AsyncClient` for every caller: the customer's key is
sent per request, so no client is ever keyed by a customer secret, and
the client keeps no cookies. Tests replace `InvMgrAPIClient._session`
with `new_upstream_session(transport=<MockTransport>)`.
"""

import logging
from http.cookiejar import CookieJar
from typing import AsyncIterator

import anyio
from httpx import (
    AsyncClient,
    HTTPError,
    ReadError,
    ReadTimeout,
    RemoteProtocolError,
    Response,
    Timeout,
)
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.core.config import settings
from app.exceptions.inv_mgr import (
    InvMgrAPIError,
    error_from_upstream,
    unavailable,
    upstream_timeout,
)
from app.throttling import FailedKeyGuard

logger = logging.getLogger(__name__)

# Header sdsadmin reads the customer's key from
# (sdsadmin settings.INV_MGR_API_KEY_HEADER_NAME).
UPSTREAM_KEY_HEADER = "INV-MGR-API-KEY"
GATEWAY_AUTH_HEADER = "SDS-GATEWAY-AUTH"
# SDS_API_URL already ends in /api/public.
UPSTREAM_PREFIX = "/inv-mgr-api/v1/"
# The success status of every read and of most writes; a route that
# answers another passes its own set (`success`).
OK = frozenset({200})


class NoCookieJar(CookieJar):
    """Stores nothing: a `Set-Cookie` from upstream (JSON or streamed
    answer) must never be sent with the next customer's request."""

    def set_cookie(self, cookie) -> None:
        return None


def new_upstream_session(**kwargs) -> AsyncClient:
    """The shared client's configuration. Tests pass `transport`.
    Redirects are not followed (httpx default, stated here)."""
    return AsyncClient(
        base_url=settings.SDS_API_URL.rstrip("/") + UPSTREAM_PREFIX,
        timeout=settings.SDS_API_TIMEOUT,
        cookies=NoCookieJar(),
        follow_redirects=False,
        **kwargs,
    )


class InvMgrAPIClient:
    _session: AsyncClient | None = None

    def __init__(self, api_key: str, guard: FailedKeyGuard | None = None):
        self._api_key = api_key
        # Told the outcome of each upstream call (failed-key limit).
        self._guard = guard

    @classmethod
    def get_session(cls) -> AsyncClient:
        if cls._session is None or cls._session.is_closed:
            cls._session = new_upstream_session()
        return cls._session

    @classmethod
    async def close(cls) -> None:
        if cls._session is not None:
            await cls._session.aclose()
        cls._session = None

    def _headers(self) -> dict[str, str]:
        headers = {UPSTREAM_KEY_HEADER: self._api_key}
        # The demo key never gets here: get_inv_mgr_client refuses it
        # with 401 KEY_INVALID, so every key here is a customer's.
        if settings.SDS_GATEWAY_SECRET:
            headers[GATEWAY_AUTH_HEADER] = settings.SDS_GATEWAY_SECRET
        return headers

    def _settle(self, message: str | None) -> None:
        if self._guard is not None:
            self._guard.settle(message)

    def _fail(self, error: InvMgrAPIError) -> InvMgrAPIError:
        if self._guard is None:
            return error
        if error.key_accepted:
            # A refusal after the key check proves the key works.
            self._guard.settle(None)
        elif error.key_unproven:
            # Neither a failed key nor a working one (an upstream 4xx
            # without an error_code): nothing counted, nothing remembered.
            self._guard.release()
        else:
            self._guard.settle(error.message)
        return error

    async def _forward(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        json: dict | list | None = None,
    ) -> dict | list:
        """Upstream JSON on a 200 answer (see `_forward_with_status`)."""
        _, body = await self._forward_with_status(
            method, path, params=params, json=json
        )
        return body

    async def _forward_with_status(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        json: dict | list | None = None,
        data: dict[str, str] | None = None,
        files: dict | None = None,
        timeout: float | None = None,
        success: frozenset[int] = OK,
        repeatable: bool = True,
        content: bytes | None = None,
    ) -> tuple[int, dict | list]:
        """The upstream status and JSON on an answer whose status is in
        `success` (the route's documented success statuses) and that has a
        body. Any other status (3xx included: redirects are never followed
        or passed on; a 2xx the route does not document), a success
        without JSON, a timeout or a connection error raises
        InvMgrAPIError with the public code. `path` is relative to
        /inv-mgr-api/v1/, e.g. "me/". `json=None` sends no JSON body;
        `content` sends these bytes as the JSON body instead (encoded by
        the caller); `data` and `files` send a multipart body. `timeout`
        replaces SDS_API_TIMEOUT as the read timeout of this call (connect,
        write and pool keep SDS_API_TIMEOUT), and running out of it is 504
        UPSTREAM_TIMEOUT. `repeatable=False` marks a write that a second
        call would do twice: once the whole request was sent, a lost
        answer (read timeout, read error, connection closed without an
        answer) means it may have been done, so that is 504
        UPSTREAM_TIMEOUT too. A failure before that (connect, write, pool:
        the request never reached upstream whole) is 503 UNAVAILABLE."""
        options = {}
        if timeout is not None:
            options["timeout"] = Timeout(
                settings.SDS_API_TIMEOUT, read=timeout
            )
        headers = self._headers()
        if content is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = await self.get_session().request(
                method,
                path.lstrip("/"),
                params=params,
                json=json,
                content=content,
                data=data,
                files=files,
                headers=headers,
                **options,
            )
        except ReadTimeout:
            unknown = timeout is not None or not repeatable
            raise self._fail(upstream_timeout() if unknown else unavailable())
        except (ReadError, RemoteProtocolError):
            raise self._fail(
                unavailable() if repeatable else upstream_timeout()
            )
        except HTTPError:
            raise self._fail(unavailable())

        body = _json_body(response)
        if response.status_code >= 400:
            raise self._fail(_upstream_error(response, body))
        if response.status_code not in success or body is None:
            # Never the body: it is not an answer this route documents.
            logger.error(
                "INV MGR API: unexpected upstream answer to %s (status %s, "
                "JSON body: %s)",
                method,
                response.status_code,
                body is not None,
            )
            raise self._fail(unavailable())
        self._settle(None)
        return response.status_code, body

    async def get(self, path: str, params: dict | None = None) -> dict | list:
        return await self._forward("GET", path, params=params)

    async def post(self, path: str, json: object = None) -> dict | list:
        return await self._forward("POST", path, json=json)

    async def prove_key(self) -> None:
        """When the failed-key guard has not seen this key work recently
        (it holds a pending slot for it), one `GET me/`: a bad key is
        counted and refused exactly as on any other route, a working key
        is remembered. For a route that must not do costly work (read a
        large body) for a key that may be made up."""
        if self._guard is not None and self._guard.unproven:
            await self._forward("GET", "me/")

    async def write(
        self,
        method: str,
        path: str,
        json: dict | None = None,
        timeout: float | None = None,
        success: frozenset[int] = OK,
        repeatable: bool = True,
        content: bytes | None = None,
    ) -> tuple[int, dict | list]:
        """A write (POST or PATCH): the upstream status (one of `success`)
        and body. `repeatable` and `content` as in
        `_forward_with_status`."""
        return await self._forward_with_status(
            method,
            path,
            json=json,
            timeout=timeout,
            success=success,
            repeatable=repeatable,
            content=content,
        )

    async def post_multipart(
        self,
        path: str,
        data: dict[str, str],
        files: dict,
        success: frozenset[int] = OK,
    ) -> tuple[int, dict | list]:
        """A multipart POST (an upload): the upstream status (one of
        `success`) and body. `files` is httpx's `{name: (filename, bytes,
        content type)}`; the same headers, cookie and redirect rules as
        every other call. A second upload starts a second job, so it is
        not repeatable (see `_forward_with_status`)."""
        return await self._forward_with_status(
            "POST",
            path,
            data=data,
            files=files,
            success=success,
            repeatable=False,
        )

    async def open_stream(self, path: str) -> Response:
        """GET a file without reading it into memory. Only a 200 is a
        file; the caller must then close the response (`iter_and_close`
        and `UpstreamFileResponse`). Upstream errors are JSON and raise
        InvMgrAPIError like `_forward`; any other status is UNAVAILABLE
        and its body is never read."""
        session = self.get_session()
        request = session.build_request(
            "GET", path.lstrip("/"), headers=self._headers()
        )
        try:
            response = await session.send(request, stream=True)
        except HTTPError:
            raise self._fail(unavailable())
        if response.status_code == 200:
            self._settle(None)
            return response
        if response.status_code < 400:
            await response.aclose()
            raise self._fail(unavailable())
        try:
            await response.aread()
        except HTTPError:
            raise self._fail(unavailable())
        finally:
            await response.aclose()
        raise self._fail(_upstream_error(response, _json_body(response)))


async def iter_and_close(response: Response) -> AsyncIterator[bytes]:
    """The body of an `open_stream` response, closed at the end, also when
    the client goes away or upstream breaks off mid-file."""
    try:
        async for chunk in response.aiter_bytes():
            yield chunk
    finally:
        await response.aclose()


class UpstreamFileResponse(StreamingResponse):
    """Streams an `open_stream` file and closes it however the answer
    ends: also when the client goes away before the first chunk, when
    `iter_and_close` never runs. Closing twice is a no-op in httpx."""

    def __init__(self, upstream: Response, headers: dict[str, str]):
        super().__init__(iter_and_close(upstream), headers=headers)
        self._upstream = upstream

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self._upstream.aclose()


def _json_body(response: Response) -> object:
    try:
        return response.json() if response.content else None
    except ValueError:
        return None


def _upstream_error(response: Response, body: object):
    return error_from_upstream(
        response.status_code, body, response.headers.get("Retry-After")
    )
