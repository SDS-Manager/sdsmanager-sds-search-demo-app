"""Review fixes of the INV MGR API gateway (DIMA-11408, 2026-12-12).

One test class per finding (the second review's L2, L3 and L5 at the end;
its H1, M1 and L4 are in test_inv_mgr_upload_routes, L1 in
test_inv_mgr_add_routes). sdsadmin is an httpx MockTransport, as in
test_inv_mgr_routes.
"""

import asyncio
import hashlib
import time
from unittest import mock

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base
from tests import test_inv_mgr_library_routes as library
from tests import test_inv_mgr_upload_routes as upload

import httpx  # noqa: E402
from fastapi import Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import throttling  # noqa: E402
from app.clients.inv_mgr_api_client import (  # noqa: E402
    InvMgrAPIClient,
    new_upstream_session,
)
from app.core.config import settings  # noqa: E402
from app.main import app  # noqa: E402
from app.throttling import limiter  # noqa: E402
from app.utils import encrypt_number  # noqa: E402

# isort: on

API_KEY = base.API_KEY
KEY_HEADER = base.KEY_HEADER
DEMO_KEY = base.DEMO_KEY
GATEWAY_SECRET = base.GATEWAY_SECRET
ME_UPSTREAM = base.ME_UPSTREAM
LEAK = base.LEAK
_envelope = base._envelope
FILE_TOKEN = library.FILE_TOKEN
SDS_UPSTREAM = library.SDS_UPSTREAM


def limit():
    return int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])


def counter(kind, *parts):
    """The raw value of one failed-key counter in the limiter store."""
    item = throttling.failed_key_limit()
    key = throttling.counter_key(item, kind, *parts)
    return limiter.limiter.storage.get(key)


def run_concurrently(calls):
    """Sends every (method, path, headers, kwargs) at once through the ASGI
    app and returns the responses in order."""

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            return await asyncio.gather(
                *[
                    client.request(method, path, headers=headers, **kwargs)
                    for method, path, headers, kwargs in calls
                ]
            )

    # Bounded: a request that hangs fails the test instead.
    return asyncio.run(asyncio.wait_for(go(), 5))


def slow_upstream(response_factory, delay=0.1):
    """An async upstream that holds every call `delay` seconds."""
    calls = []

    async def handler(request):
        calls.append(request)
        await asyncio.sleep(delay)
        return response_factory()

    InvMgrAPIClient._session = new_upstream_session(
        transport=httpx.MockTransport(handler)
    )
    return calls


class FixTestCase(base.InvMgrTestCase):
    ip = "203.0.113.50"

    def stub_upstream(self, *responses):
        stub = base.UpstreamStub(*responses)
        InvMgrAPIClient._session = new_upstream_session(
            transport=httpx.MockTransport(stub)
        )
        return stub

    def me_calls(self, count, key=API_KEY, ip=None):
        headers = {"X-Real-IP": ip or self.ip, "X-INV-MGR-API-KEY": key}
        return [("GET", "/inv-mgr/v1/me", headers, {})] * count


# 1. The failed-key limit cannot be raced.
class FailedKeyRaceTest(FixTestCase):
    def test_simultaneous_bad_keys_reach_upstream_at_most_limit_times(self):
        calls = slow_upstream(
            lambda: httpx.Response(
                401, json=_envelope("INV_MGR_API_KEY_INVALID")
            )
        )

        responses = run_concurrently(self.me_calls(40, key="junk"))

        codes = [r.status_code for r in responses]
        self.assertLessEqual(len(calls), limit())
        self.assertEqual(codes.count(401), len(calls))
        self.assertEqual(codes.count(429), 40 - len(calls))
        refused = next(r for r in responses if r.status_code == 429)
        self.assertEqual(
            refused.json(),
            {"message": "RATE_LIMITED", "details": {"limit": "failed_key_ip"}},
        )

    def test_simultaneous_different_bad_keys_are_bounded_too(self):
        calls = slow_upstream(
            lambda: httpx.Response(
                401, json=_envelope("INV_MGR_API_KEY_INVALID")
            )
        )
        requests = [
            (
                "GET",
                "/inv-mgr/v1/me",
                {"X-Real-IP": self.ip, "X-INV-MGR-API-KEY": f"guess-{n}"},
                {},
            )
            for n in range(40)
        ]

        run_concurrently(requests)

        self.assertLessEqual(len(calls), limit())

    def test_cold_good_burst_is_capped_at_once_then_passes_when_warm(self):
        calls = slow_upstream(lambda: httpx.Response(200, json=ME_UPSTREAM))

        started = time.monotonic()
        cold = run_concurrently(self.me_calls(40))
        cold_seconds = time.monotonic() - started
        warm = run_concurrently(self.me_calls(40))

        cold_codes = [r.status_code for r in cold]
        cold_calls = len(calls) - 40
        self.assertGreaterEqual(cold_calls, 1)
        self.assertLessEqual(cold_calls, limit())
        self.assertEqual(cold_codes.count(200), cold_calls)
        self.assertEqual(cold_codes.count(429), 40 - cold_calls)
        refused = [r for r in cold if r.status_code == 429]
        self.assertEqual({r.headers["Retry-After"] for r in refused}, {"1"})
        self.assertEqual(
            refused[0].json(),
            {"message": "RATE_LIMITED", "details": {"limit": "failed_key_ip"}},
        )
        # Refused at once: nobody waits for the slow upstream twice.
        self.assertLess(cold_seconds, 1.0)
        # After one success the same key skips the pending slot.
        self.assertEqual([r.status_code for r in warm], [200] * 40)
        self.assertEqual(counter("ip", self.ip), 0)
        self.assertEqual(counter("pending", self.ip), 0)

    def test_good_key_after_bad_ones_is_not_charged(self):
        self.stub_upstream(
            *[
                httpx.Response(401, json=_envelope("INV_MGR_API_KEY_INVALID"))
                for _ in range(limit() - 1)
            ],
            *[httpx.Response(200, json=ME_UPSTREAM) for _ in range(20)],
        )

        bad = [
            self.get_me({"X-INV-MGR-API-KEY": "guess"})
            for _ in range(limit() - 1)
        ]
        good = [self.get_me(KEY_HEADER) for _ in range(20)]

        self.assertEqual({r.status_code for r in bad}, {401})
        self.assertEqual({r.status_code for r in good}, {200})
        self.assertEqual(counter("ip", self.ip), limit() - 1)
        self.assertEqual(counter("pending", self.ip), 0)

    def test_give_back_never_goes_below_zero(self):
        item = throttling.failed_key_limit()
        key = throttling.counter_key(item, "pending", self.ip)
        storage = limiter.limiter.storage

        throttling.give_back(storage, key, item)

        self.assertEqual(storage.get(key), 0)


# 2. Keys refused with 403 at the authentication stage are limited per
# client IP + key digest.
class AuthStage403LimitTest(FixTestCase):
    def test_auth_stage_403_codes_are_limited_per_ip_and_key(self):
        for code in (
            "INV_MGR_API_PERSONAL_KEY_REQUIRED",
            "INV_MGR_API_KEY_INACTIVE",
            "INV_MGR_API_SUBSCRIPTION_REQUIRED",
        ):
            with self.subTest(code=code):
                limiter.reset()
                stub = self.stub_upstream(
                    *[
                        httpx.Response(403, json=_envelope(code))
                        for _ in range(limit())
                    ],
                    httpx.Response(200, json=ME_UPSTREAM),
                    httpx.Response(200, json=ME_UPSTREAM),
                )
                dead = {"X-INV-MGR-API-KEY": "dead-key"}

                answers = [self.get_me(dead) for _ in range(limit())]
                refused = self.get_me(dead)
                other_key_same_ip = self.get_me(KEY_HEADER)
                same_key_other_ip = self.get_me(dead, ip="198.51.100.77")

                self.assertEqual({a.status_code for a in answers}, {403})
                self.assertEqual(refused.status_code, 429)
                self.assertEqual(
                    refused.json(),
                    {
                        "message": "RATE_LIMITED",
                        "details": {"limit": "failed_key"},
                    },
                )
                self.assertGreater(int(refused.headers["Retry-After"]), 0)
                self.assertEqual(other_key_same_ip.status_code, 200)
                self.assertEqual(same_key_other_ip.status_code, 200)
                self.assertEqual(len(stub.requests), limit() + 2)

    def test_authenticated_403s_are_not_counted(self):
        for code in ("INV_MGR_API_SCOPE_REQUIRED", "MCP_ROLE_NOT_PERMITTED"):
            with self.subTest(code=code):
                limiter.reset()
                calls = limit() * 2
                stub = self.stub_upstream(
                    *[
                        httpx.Response(403, json=_envelope(code))
                        for _ in range(calls)
                    ]
                )

                answers = [self.get_me(KEY_HEADER) for _ in range(calls)]

                self.assertEqual({a.status_code for a in answers}, {403})
                self.assertEqual(len(stub.requests), calls)

    def test_store_holds_a_digest_never_the_key(self):
        self.stub_upstream(
            httpx.Response(
                403, json=_envelope("INV_MGR_API_PERSONAL_KEY_REQUIRED")
            )
        )

        self.get_me({"X-INV-MGR-API-KEY": "dead-key"})

        storage = limiter.limiter.storage
        keys = " ".join(storage.storage.keys())
        self.assertNotIn("dead-key", keys)
        self.assertIn(hashlib.sha256(b"dead-key").hexdigest(), keys)


# 3. The demo key is refused at the gateway.
class DemoKeyTest(FixTestCase):
    def test_demo_key_is_key_invalid_without_upstream_call(self):
        stub = self.stub_upstream()

        with mock.patch.object(
            settings, "SDS_API_KEY", DEMO_KEY
        ), mock.patch.object(settings, "SDS_GATEWAY_SECRET", GATEWAY_SECRET):
            answers = [
                self.get_me({"X-INV-MGR-API-KEY": DEMO_KEY})
                for _ in range(limit())
            ]
            refused = self.get_me({"X-INV-MGR-API-KEY": DEMO_KEY})

        self.assertEqual(
            [a.json() for a in answers],
            [{"message": "KEY_INVALID", "details": {}}] * limit(),
        )
        self.assertEqual({a.status_code for a in answers}, {401})
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(stub.requests, [])

    def test_empty_demo_setting_refuses_nothing(self):
        stub = self.stub_upstream(httpx.Response(200, json=ME_UPSTREAM))

        with mock.patch.object(settings, "SDS_API_KEY", ""):
            response = self.get_me(KEY_HEADER)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(stub.requests), 1)

    def test_demo_key_is_compared_in_constant_time(self):
        self.stub_upstream()

        with mock.patch.object(settings, "SDS_API_KEY", DEMO_KEY), mock.patch(
            "app.api.dependencies.hmac.compare_digest", return_value=True
        ) as compare:
            response = self.get_me({"X-INV-MGR-API-KEY": "anything"})

        compare.assert_called()
        self.assertEqual(response.json()["message"], "KEY_INVALID")

    def test_gateway_secret_goes_with_every_upstream_call(self):
        stub = self.stub_upstream(httpx.Response(200, json=ME_UPSTREAM))

        with mock.patch.object(
            settings, "SDS_GATEWAY_SECRET", GATEWAY_SECRET
        ), mock.patch.object(settings, "SDS_API_KEY", None):
            self.get_me(KEY_HEADER)

        self.assertEqual(
            stub.requests[0].headers["SDS-GATEWAY-AUTH"], GATEWAY_SECRET
        )


# 4. The shared client never stores or sends cookies.
class CookieTest(FixTestCase):
    def test_set_cookie_never_reaches_the_next_customer(self):
        seen = []

        def handler(request):
            seen.append(request.headers.get("cookie"))
            if request.url.path.endswith("/files/abc/"):
                return httpx.Response(
                    200,
                    headers={
                        "Content-Type": "application/pdf",
                        "Set-Cookie": "sessionid=STREAMED; Path=/",
                    },
                    content=b"%PDF",
                )
            return httpx.Response(
                200,
                json=ME_UPSTREAM,
                headers={"Set-Cookie": "sessionid=CUSTOMER_A; Path=/"},
            )

        InvMgrAPIClient._session = None
        with mock.patch(
            "app.clients.inv_mgr_api_client.new_upstream_session",
            lambda: new_upstream_session(
                transport=httpx.MockTransport(handler)
            ),
        ):
            self.get_me({"X-INV-MGR-API-KEY": "key-A"})
            self.get_me({"X-INV-MGR-API-KEY": "key-B"})
            self.client.get(
                "/inv-mgr/v1/files/abc",
                headers={"X-Real-IP": self.ip, **KEY_HEADER},
            )
            self.get_me({"X-INV-MGR-API-KEY": "key-C"})

        self.assertEqual(seen, [None, None, None, None])
        self.assertEqual(len(InvMgrAPIClient.get_session().cookies), 0)


# 5. Unknown upstream 401 / 403.
class UnknownAuthStatusTest(FixTestCase):
    def test_unknown_401_is_key_invalid_and_counted(self):
        stub = self.stub_upstream(
            *[
                httpx.Response(401, json={"detail": "Not authenticated."})
                for _ in range(limit())
            ]
        )

        answers = [self.get_me(KEY_HEADER) for _ in range(limit())]
        refused = self.get_me(KEY_HEADER)

        self.assertEqual(
            answers[0].json(), {"message": "KEY_INVALID", "details": {}}
        )
        self.assertEqual(answers[0].status_code, 401)
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(len(stub.requests), limit())

    def test_unknown_403_is_forbidden(self):
        self.stub_upstream(httpx.Response(403, json=_envelope("NEW_CODE")))

        response = self.get_me(KEY_HEADER)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.json(), {"message": "FORBIDDEN", "details": {}}
        )


# 6. Redirects and odd success codes.
class OddSuccessStatusTest(FixTestCase):
    def test_json_routes_accept_2xx_only(self):
        for upstream_status in (301, 302, 304, 307):
            with self.subTest(status=upstream_status):
                self.stub_upstream(
                    httpx.Response(
                        upstream_status,
                        json=ME_UPSTREAM,
                        headers={"Location": "http://elsewhere/"},
                    )
                )

                response = self.get_me(KEY_HEADER)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json(), {"message": "UNAVAILABLE", "details": {}}
                )
                self.assertNotIn("Location", response.headers)

    def test_file_route_accepts_200_only(self):
        for upstream_status in (201, 206, 302, 307):
            with self.subTest(status=upstream_status):
                self.stub_upstream(
                    httpx.Response(
                        upstream_status,
                        headers={
                            "Location": "http://elsewhere/",
                            "Content-Type": "text/html",
                        },
                        content=b"<html>moved</html>",
                    )
                )

                response = self.client.get(
                    "/inv-mgr/v1/files/abc",
                    headers={"X-Real-IP": self.ip, **KEY_HEADER},
                )

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json(), {"message": "UNAVAILABLE", "details": {}}
                )
                self.assertNotIn(b"moved", response.content)


# 7. The upstream file is closed when the client goes before the body.
class StreamCloseTest(FixTestCase):
    def run_file_request(self, await_send):
        closed = []

        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"%PDF"
                await asyncio.sleep(5)
                yield b"rest"

            async def aclose(self):
                closed.append(True)

        def handler(request):
            return httpx.Response(
                200,
                headers={"Content-Type": "application/pdf"},
                stream=Stream(),
            )

        InvMgrAPIClient._session = new_upstream_session(
            transport=httpx.MockTransport(handler)
        )
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/inv-mgr/v1/files/abc",
            "raw_path": b"/inv-mgr/v1/files/abc",
            "query_string": b"",
            "headers": [
                (b"x-inv-mgr-api-key", API_KEY.encode()),
                (b"x-real-ip", self.ip.encode()),
            ],
            "http_version": "1.1",
            "scheme": "http",
            "server": ("testserver", 80),
            "client": (self.ip, 1),
            "root_path": "",
            "app": app,
        }
        received = {"count": 0}

        async def receive():
            received["count"] += 1
            if received["count"] == 1:
                return {
                    "type": "http.request",
                    "body": b"",
                    "more_body": False,
                }
            return {"type": "http.disconnect"}

        async def send(message):
            if await_send:
                await asyncio.sleep(0)

        async def go():
            await asyncio.wait_for(app(scope, receive, send), 3)
            return list(closed)

        return asyncio.run(go())

    def test_upstream_closed_on_early_disconnect(self):
        for await_send in (True, False):
            with self.subTest(await_send=await_send):
                limiter.reset()
                closed = self.run_file_request(await_send)

                self.assertTrue(closed)


# 8. The failed-key counter store is unavailable.
class StorageOutageTest(FixTestCase):
    def test_good_key_passes_when_the_store_is_down(self):
        stub = self.stub_upstream(httpx.Response(200, json=ME_UPSTREAM))
        storage = limiter.limiter.storage

        with mock.patch.object(
            storage, "get", side_effect=ConnectionError("redis down")
        ), mock.patch.object(
            storage, "incr", side_effect=ConnectionError("redis down")
        ), self.assertLogs(
            "app.throttling", "ERROR"
        ) as logs:
            response = self.get_me(KEY_HEADER)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(stub.requests), 1)
        output = "\n".join(logs.output)
        self.assertNotIn(API_KEY, output)
        self.assertNotIn(self.ip, output)

    def test_failed_key_answers_pass_when_the_store_is_down(self):
        self.stub_upstream(
            httpx.Response(401, json=_envelope("INV_MGR_API_KEY_INVALID"))
        )
        storage = limiter.limiter.storage

        with mock.patch.object(
            storage, "get", side_effect=ConnectionError("redis down")
        ), mock.patch.object(
            storage, "incr", side_effect=ConnectionError("redis down")
        ), self.assertLogs(
            "app.throttling", "ERROR"
        ):
            bad = self.get_me({"X-INV-MGR-API-KEY": "guess"})
            missing = self.get_me()

        self.assertEqual(bad.status_code, 401)
        self.assertEqual(missing.status_code, 401)


# 9. With PUBLIC_BASE_URL empty, downloadLink is built only on a local
# host (test_inv_mgr_fourth_review_fixes covers every other host).
class DownloadLinkSchemeTest(FixTestCase):
    def post_sds(self, host):
        return self.client.post(
            "/inv-mgr/v1/products/sds",
            json={"ids": [5501]},
            headers={"X-Real-IP": self.ip, "Host": host, **KEY_HEADER},
        )

    def test_local_host_keeps_its_scheme(self):
        for host, expected in (
            ("localhost:8003", "http://localhost:8003"),
            ("127.0.0.1:8003", "http://127.0.0.1:8003"),
            ("testserver", "http://testserver"),
        ):
            with self.subTest(host=host):
                self.stub_upstream(httpx.Response(200, json=SDS_UPSTREAM))

                with mock.patch.object(settings, "PUBLIC_BASE_URL", ""):
                    response = self.post_sds(host)

                self.assertEqual(
                    response.json()[0]["downloadLink"],
                    f"{expected}/inv-mgr/v1/files/{FILE_TOKEN}",
                )

    def test_public_host_is_unavailable(self):
        for host in ("api.example.test", "api.example.test:8443"):
            with self.subTest(host=host):
                stub = self.stub_upstream()

                with mock.patch.object(
                    settings, "PUBLIC_BASE_URL", ""
                ), self.assertLogs("app.api.inv_mgr", "ERROR"):
                    response = self.post_sds(host)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(stub.requests, [])


# 10. An unknown /inv-mgr/ path is NOT_FOUND.
class UnknownPathTest(FixTestCase):
    def test_unknown_path_is_not_found(self):
        response = self.client.get(
            "/inv-mgr/v1/no-such-route", headers=KEY_HEADER
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(), {"message": "NOT_FOUND", "details": {}}
        )

    def test_bad_file_token_keeps_id_not_found(self):
        self.stub_upstream()

        response = self.client.get(
            "/inv-mgr/v1/files/a$b",
            headers={"X-Real-IP": self.ip, **KEY_HEADER},
        )

        self.assertEqual(
            response.json(), {"message": "ID_NOT_FOUND", "details": {}}
        )

    def test_not_found_is_documented(self):
        schema = self.client.get("/openapi.json").json()

        tags = {tag["name"]: tag["description"] for tag in schema["tags"]}
        self.assertIn("NOT_FOUND", tags["INV MGR API"])


# 11. The POST /products/sds body is capped and must be a JSON object.
class SdsBodyTest(FixTestCase):
    def post_sds(self, **kwargs):
        headers = {"X-Real-IP": self.ip, **KEY_HEADER}
        headers.update(kwargs.pop("headers", {}))
        return self.client.post(
            "/inv-mgr/v1/products/sds", headers=headers, **kwargs
        )

    def assert_body_refused(self, response, stub, details):
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"message": "INVALID_REQUEST", "details": details}
        )
        self.assertEqual(stub.requests, [])
        # Refused after the key check: its pending slot is given back.
        self.assertEqual(counter("pending", self.ip), 0)

    def test_body_over_the_cap_is_400(self):
        stub = self.stub_upstream()
        body = b'{"ids": [' + b"1," * 40000 + b"1]}"

        response = self.post_sds(
            content=body, headers={"Content-Type": "application/json"}
        )

        self.assert_body_refused(response, stub, {"field": "body"})

    def test_cap_is_a_setting_and_checks_content_length(self):
        stub = self.stub_upstream()

        with mock.patch.object(settings, "INV_MGR_MAX_JSON_BODY_BYTES", 10):
            response = self.post_sds(json={"ids": [5501, 5502]})

        self.assert_body_refused(response, stub, {"field": "body"})

    def test_body_without_content_length_stops_at_the_cap(self):
        stub = self.stub_upstream()
        read = []

        def chunks():
            for _ in range(100):
                read.append(1)
                yield b" " * 1024

        with mock.patch.object(settings, "INV_MGR_MAX_JSON_BODY_BYTES", 4096):
            response = self.post_sds(
                content=chunks(),
                headers={"Content-Type": "application/json"},
            )

        self.assert_body_refused(response, stub, {"field": "body"})

    def test_two_hundred_ids_fit_under_the_default(self):
        self.stub_upstream(httpx.Response(200, json=[]))

        response = self.post_sds(
            json={"ids": list(range(10**8, 10**8 + 200))}
        )

        self.assertEqual(response.status_code, 200)

    def test_non_object_body_is_400_without_upstream_call(self):
        for body in (b"[5501]", b'"ids"', b"5501", b"null", b"true"):
            with self.subTest(body=body):
                stub = self.stub_upstream()

                response = self.post_sds(
                    content=body,
                    headers={"Content-Type": "application/json"},
                )

                self.assert_body_refused(response, stub, {})

    def test_deeply_nested_json_is_400(self):
        stub = self.stub_upstream()
        body = b'{"ids": ' + b"[" * 20000 + b"]" * 20000 + b"}"

        response = self.post_sds(
            content=body, headers={"Content-Type": "application/json"}
        )

        self.assert_body_refused(response, stub, {})


# Trailing slash: no redirect under /inv-mgr/.
class TrailingSlashTest(FixTestCase):
    def test_slash_variant_is_served_not_redirected(self):
        self.stub_upstream(httpx.Response(200, json=ME_UPSTREAM))

        response = self.client.get(
            "/inv-mgr/v1/me/",
            headers={"X-Real-IP": self.ip, **KEY_HEADER},
            follow_redirects=False,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), base.ME_PUBLIC)

    def test_no_inv_mgr_path_answers_a_redirect(self):
        for method, path in (
            ("GET", "/inv-mgr/v1/locations/"),
            ("GET", "/inv-mgr/v1/products/"),
            ("POST", "/inv-mgr/v1/products/sds/"),
            ("GET", f"/inv-mgr/v1/files/{FILE_TOKEN}/"),
            ("GET", "/inv-mgr/v1/me//"),
            ("GET", "/inv-mgr/v1/no-such-route/"),
            ("GET", "/inv-mgr/v1/"),
            ("GET", "/inv-mgr/v1"),
            ("GET", "/inv-mgr/"),
        ):
            with self.subTest(path=path):
                limiter.reset()
                self.stub_upstream(httpx.Response(503))

                response = self.client.request(
                    method,
                    path,
                    headers={"X-Real-IP": self.ip, **KEY_HEADER},
                    follow_redirects=False,
                )

                self.assertFalse(300 <= response.status_code < 400)
                self.assertNotIn("Location", response.headers)

    def test_openapi_lists_each_route_once(self):
        paths = self.client.get("/openapi.json").json()["paths"]

        inv_mgr = [p for p in paths if p.startswith("/inv-mgr/")]
        self.assertEqual(sorted(inv_mgr), sorted(library.INV_MGR_PATHS))

    def test_sds_slash_redirect_is_unchanged(self):
        for method, path in (
            ("POST", "/sds/details"),
            ("POST", "/sds/search"),
            ("GET", "/sds/getExtractionStatus"),
        ):
            with self.subTest(path=path):
                response = self.client.request(
                    method, path, follow_redirects=False
                )

                self.assertEqual(response.status_code, 307)
                self.assertEqual(
                    response.headers["Location"], f"http://testserver{path}/"
                )
                self.assertEqual(response.content, b"")


async def _limited_probe(request: Request):
    return {}


# 12. The /inv-mgr/ slowapi branch answers the time left.
class SlowapiRetryAfterTest(FixTestCase):
    probe_path = "/inv-mgr/v1/_test-slowapi"

    @classmethod
    def setUpClass(cls):
        app.add_api_route(
            cls.probe_path,
            limiter.limit("1/hour")(_limited_probe),
            include_in_schema=False,
        )

    @classmethod
    def tearDownClass(cls):
        app.router.routes[:] = [
            route
            for route in app.router.routes
            if getattr(route, "path", None) != cls.probe_path
        ]

    def test_retry_after_is_the_time_left(self):
        client = TestClient(app, raise_server_exceptions=False)
        headers = {"X-Real-IP": self.ip}
        first = client.get(self.probe_path, headers=headers)
        storage = limiter.limiter.storage
        for key in list(storage.expirations):
            storage.expirations[key] = time.time() + 10

        refused = client.get(self.probe_path, headers=headers)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(
            refused.json(),
            {"message": "RATE_LIMITED", "details": {"limit": "ip"}},
        )
        self.assertIn(int(refused.headers["Retry-After"]), (10, 11))


# -- second review (2026-12-12) -------------------------------------------

WRITE_404_CASES = (
    # (method, public path, body, ids upstream names, public ids)
    ("PATCH", "products/5501", {"sku": "A"}, [5501, 999], [5501]),
    ("PATCH", "locations/7", {"parentId": 9}, [9, 7, 8], [9, 7]),
    ("POST", "locations", {"name": "A", "parentId": 7}, [7, 8], [7]),
    ("POST", "locations", {"name": "A"}, [7], None),
    ("POST", "products/5501/move", {"locationId": 14}, [14, 77], [14]),
    ("POST", "products/5501/copy", {"locationId": 14}, [5501, 3], [5501]),
    ("POST", "products/5501/archive", None, [5501, 285382], [5501]),
    ("POST", "products/5501/restore", None, ["5501", True], None),
    (
        "POST",
        "products/by-url",
        {"url": "https://x.example/a.pdf", "locationId": 12},
        [12, 285382],
        [12],
    ),
)


def sds_token(number):
    return encrypt_number(number, settings.SECRET_KEY).decode()


class WriteNotFoundIdsTest(upload.UploadRouteTestCase):
    """L2: on every write, an upstream 404 names only ids the gateway
    sent (path id, body location ids), as the client sent them."""

    def test_only_sent_ids_are_returned(self):
        for method, path, body, upstream_ids, public in WRITE_404_CASES:
            with self.subTest(path=path, ids=upstream_ids):
                self.stub_upstream(
                    httpx.Response(
                        404,
                        json=_envelope(
                            "INV_MGR_API_NOT_FOUND", ids=upstream_ids
                        ),
                    )
                )

                response = self.call(method, path, json=body)

                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.json(),
                    {
                        "message": "ID_NOT_FOUND",
                        "details": {"ids": public} if public else {},
                    },
                )

    def test_by_pdf_names_the_location_only(self):
        for upstream_ids, details in (
            ([12, 285382], {"ids": [12]}),
            ([99], {}),
        ):
            with self.subTest(ids=upstream_ids):
                self.stub_upstream(
                    httpx.Response(
                        404,
                        json=_envelope(
                            "INV_MGR_API_NOT_FOUND", ids=upstream_ids
                        ),
                    )
                )

                response = self.by_pdf(data={"locationId": "0012"})

                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json()["details"], details)


class SuccessStatusAllowListTest(upload.UploadRouteTestCase):
    """L3: each route passes only its documented success status; any
    other, or a body that does not fit the schema, is 503 UNAVAILABLE,
    logged at error level without the body."""

    SECRET = "upstream-body-secret"

    def assert_unavailable(self, logger, call, *args, **kwargs):
        with self.assertLogs(logger, "ERROR") as logs:
            response = call(*args, **kwargs)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(), {"message": "UNAVAILABLE", "details": {}}
        )
        self.assertNotIn(self.SECRET, response.text)
        self.assertNotIn(self.SECRET, " ".join(logs.output))

    def test_undocumented_status(self):
        for path, method, body, answer, up_status in (
            ("me", "GET", None, ME_UPSTREAM, 201),
            ("locations", "GET", None, library.LOCATIONS_UPSTREAM, 203),
            ("sds-requests/5", "GET", None, {"id": 5}, 202),
            ("products/sds", "POST", {"ids": [1]}, SDS_UPSTREAM, 201),
            (
                "products/by-sds-id",
                "POST",
                {"sdsId": sds_token(285382)},
                None,
                202,
            ),
            (
                "products/by-url",
                "POST",
                {"url": "https://x.example/a.pdf", "locationId": 12},
                upload._status(),
                200,
            ),
            (f"products/uploads/{upload.UPLOAD_ID}", "GET", None, {}, 204),
        ):
            with self.subTest(path=path, status=up_status):
                payload = {"note": self.SECRET}
                if isinstance(answer, dict):
                    payload = {**answer, **payload}
                self.stub_upstream(httpx.Response(up_status, json=payload))
                if path == "products/by-sds-id":
                    body = {"sdsId": body["sdsId"], "locationId": 12}

                self.assert_unavailable(
                    "app.clients.inv_mgr_api_client",
                    self.call,
                    method,
                    path,
                    json=body,
                )

    def test_by_pdf_accepts_202_only(self):
        for up_status in (200, 201, 204):
            with self.subTest(status=up_status):
                self.stub_upstream(
                    httpx.Response(
                        up_status, json={**upload._status(), "x": self.SECRET}
                    )
                )

                self.assert_unavailable(
                    "app.clients.inv_mgr_api_client", self.by_pdf
                )

    def test_documented_statuses_pass(self):
        product = upload.writes.PRODUCT_UPSTREAM
        token = sds_token(285382)
        for up_status in (200, 201):
            with self.subTest(status=up_status):
                self.stub_upstream(httpx.Response(up_status, json=product))

                response = self.call(
                    "POST",
                    "products/by-sds-id",
                    json={"sdsId": token, "locationId": 12},
                )

                self.assertEqual(response.status_code, up_status)

    def test_body_that_does_not_fit_the_schema(self):
        for path, answer in (
            ("me", {"user_id": self.SECRET}),
            ("locations", {"items": self.SECRET}),
            (f"products/uploads/{upload.UPLOAD_ID}", {"status": self.SECRET}),
        ):
            with self.subTest(path=path):
                self.stub_upstream(httpx.Response(200, json=answer))

                self.assert_unavailable(
                    "app.api.inv_mgr", self.call, "GET", path
                )


class CodelessClientErrorTest(FixTestCase):
    """L5: an upstream 4xx without an error_code proves nothing about the
    key: not remembered as working, not counted as failed."""

    def good(self):
        return counter("good", throttling.key_digest(API_KEY))

    def test_codeless_4xx_is_unproven(self):
        for up_status, message in (
            (400, "INVALID_REQUEST"),
            (403, "FORBIDDEN"),
            (405, "INVALID_REQUEST"),
            (413, "INVALID_REQUEST"),
            (415, "INVALID_REQUEST"),
        ):
            with self.subTest(status=up_status):
                limiter.reset()
                self.stub_upstream(
                    httpx.Response(up_status, content=b"<html>edge</html>")
                )

                response = self.get_me(KEY_HEADER)

                self.assertEqual(
                    response.status_code,
                    400 if up_status in (400, 415) else up_status,
                )
                self.assertEqual(response.json()["message"], message)
                self.assertEqual(self.good(), 0)
                self.assertEqual(counter("ip", self.ip), 0)

    def test_coded_4xx_still_proves_the_key(self):
        self.stub_upstream(
            httpx.Response(400, json=_envelope("DEFAULT_BAD_REQUEST"))
        )

        self.get_me(KEY_HEADER)

        self.assertEqual(self.good(), 1)

    def test_codeless_401_still_counts(self):
        self.stub_upstream(httpx.Response(401, content=b""))

        response = self.get_me(KEY_HEADER)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(counter("ip", self.ip), 1)
        self.assertEqual(self.good(), 0)

    def test_unproven_call_gives_back_its_pending_slot(self):
        self.stub_upstream(httpx.Response(400, content=b""))

        self.get_me(KEY_HEADER)

        self.assertEqual(counter("pending", self.ip), 0)
