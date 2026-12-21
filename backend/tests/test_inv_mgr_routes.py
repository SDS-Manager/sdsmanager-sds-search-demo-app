"""Gateway routes of the INV MGR API (DIMA-11408).

The upstream sdsadmin API is replaced by an httpx MockTransport, so these
tests run offline: `python -m pytest tests` from backend/.
"""

import os
import unittest
from unittest import mock

from cryptography.fernet import Fernet

os.environ.setdefault("SDS_API_URL", "http://upstream.test/api/public")
os.environ.setdefault("SECRET_KEY", Fernet.generate_key().decode())
os.environ.setdefault("CORS_ORIGINS", '["http://localhost:3000"]')
os.environ.setdefault("CORS_ALLOW_CREDENTIALS", "true")
os.environ.setdefault("CORS_ALLOW_METHODS", '["*"]')
os.environ.setdefault("CORS_ALLOW_HEADERS", '["*"]')

import httpx  # noqa: E402
from fastapi import Query  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pydantic import BaseModel, ValidationError  # noqa: E402

from app.api.sds import router as sds_router  # noqa: E402
from app.clients.inv_mgr_api_client import (  # noqa: E402
    InvMgrAPIClient,
    new_upstream_session,
)
from app.clients.sds_api_client import SDSAPIClient  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.exceptions.inv_mgr import InvMgrAPIError  # noqa: E402
from app.main import app  # noqa: E402
from app.schemas.inv_mgr import (  # noqa: E402
    InvMgrListSchema,
    MeSchema,
    OpaqueSdsId,
    SdsIdInput,
)
from app.throttling import limiter  # noqa: E402
from app.utils import decrypt_to_number, encrypt_number  # noqa: E402

API_KEY = "test-inv-mgr-key"
KEY_HEADER = {"X-INV-MGR-API-KEY": API_KEY}
DEMO_KEY = "demo-key-must-never-go-upstream"
GATEWAY_SECRET = "test-gateway-secret"
ALLOWED_ORIGIN = "http://localhost:3000"
UPSTREAM_BASE = settings.SDS_API_URL.rstrip("/") + "/inv-mgr-api/v1/"
ME_UPSTREAM = {
    "user_id": 4711,
    "customer_id": 1203,
    "key_hint": "a1b2c3d4****9f2c",
    "key_kind": "personal",
    "scopes": ["location:read", "sds:read"],
}
# ME_UPSTREAM has no search balance fields (sdsadmin before slice 3c) and
# no account fields (before slice 4a): they are null.
# test_inv_mgr_search_routes and test_inv_mgr_list_routes cover them sent.
ME_ACCOUNT_NULL = {
    "permissions": None,
    "planName": None,
    "isTrial": None,
    "planSdsLimit": None,
    "sdsCount": None,
    "planSdsRemaining": None,
    "sdsRequestCount": None,
    "addLimit": None,
    "addUsed": None,
    "addRemaining": None,
    "addResetsAt": None,
    "addWindowDays": None,
}
ME_PUBLIC = {
    "userId": 4711,
    "customerId": 1203,
    "keyHint": "a1b2c3d4****9f2c",
    "keyKind": "personal",
    "scopes": ["location:read", "sds:read"],
    "globalSearchLimit": None,
    "globalSearchRemaining": None,
    "globalSearchResetsAt": None,
    "globalSearchStaffGrant": None,
    "globalSearchStaffGrantEndsOn": None,
    **ME_ACCOUNT_NULL,
}
LEAK = "Traceback: secret internal detail"


def _envelope(error_code, **extra):
    return {
        "success": False,
        "error_code": error_code,
        "error_message": LEAK,
        "not_show_snackbar": False,
        **extra,
    }


class UpstreamStub:
    """Records every upstream request and answers from a queue."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class InvMgrTestCase(unittest.TestCase):
    ip = "192.0.2.10"

    def setUp(self):
        limiter.reset()
        InvMgrAPIClient._session = None
        self.client = TestClient(app, raise_server_exceptions=False)

    def tearDown(self):
        InvMgrAPIClient._session = None
        limiter.reset()

    def stub_upstream(self, *responses):
        stub = UpstreamStub(*responses)
        # The production client configuration, on a mock transport.
        InvMgrAPIClient._session = new_upstream_session(
            transport=httpx.MockTransport(stub)
        )
        return stub

    def get_me(self, headers=None, ip=None, **kwargs):
        headers = {"X-Real-IP": ip or self.ip, **(headers or {})}
        return self.client.get("/inv-mgr/v1/me", headers=headers, **kwargs)


class MeRouteTest(InvMgrTestCase):
    def test_forwards_to_upstream_me_with_both_headers(self):
        stub = self.stub_upstream(httpx.Response(200, json=ME_UPSTREAM))

        with mock.patch.object(
            settings, "SDS_GATEWAY_SECRET", GATEWAY_SECRET
        ), mock.patch.object(settings, "SDS_API_KEY", DEMO_KEY):
            response = self.get_me(KEY_HEADER)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), ME_PUBLIC)
        self.assertEqual(len(stub.requests), 1)
        upstream = stub.requests[0]
        self.assertEqual(upstream.method, "GET")
        self.assertEqual(upstream.url.path, "/api/public/inv-mgr-api/v1/me/")
        self.assertEqual(upstream.headers["INV-MGR-API-KEY"], API_KEY)
        self.assertEqual(upstream.headers["SDS-GATEWAY-AUTH"], GATEWAY_SECRET)
        self.assertNotIn("X-INV-MGR-API-KEY", upstream.headers)
        self.assertNotIn("SDS-SEARCH-ACCESS-API-KEY", upstream.headers)

    def test_no_gateway_secret_header_when_unset(self):
        stub = self.stub_upstream(httpx.Response(200, json=ME_UPSTREAM))

        with mock.patch.object(settings, "SDS_GATEWAY_SECRET", None):
            self.get_me(KEY_HEADER)

        self.assertNotIn("SDS-GATEWAY-AUTH", stub.requests[0].headers)

    def test_extra_upstream_fields_are_not_published(self):
        self.stub_upstream(
            httpx.Response(200, json={**ME_UPSTREAM, "internal": "x"})
        )

        response = self.get_me(KEY_HEADER)

        self.assertEqual(response.json(), ME_PUBLIC)

    def test_session_targets_inv_mgr_api_under_sds_api_url(self):
        session = InvMgrAPIClient.get_session()

        self.assertEqual(str(session.base_url), UPSTREAM_BASE)
        self.assertNotIn("INV-MGR-API-KEY", session.headers)

    def test_lifespan_closes_the_shared_client(self):
        stub_session = httpx.AsyncClient(
            transport=httpx.MockTransport(UpstreamStub())
        )
        InvMgrAPIClient._session = stub_session

        with TestClient(app):
            pass

        self.assertTrue(stub_session.is_closed)
        self.assertIsNone(InvMgrAPIClient._session)


class KeyHeaderTest(InvMgrTestCase):
    def assert_key_missing_without_upstream_call(self, response, stub):
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.json(), {"message": "KEY_MISSING", "details": {}}
        )
        self.assertEqual(stub.requests, [])

    def test_no_key_is_401_without_upstream_call(self):
        stub = self.stub_upstream()

        response = self.get_me()

        self.assert_key_missing_without_upstream_call(response, stub)

    def test_empty_key_is_401_without_upstream_call(self):
        stub = self.stub_upstream()

        response = self.get_me({"X-INV-MGR-API-KEY": ""})

        self.assert_key_missing_without_upstream_call(response, stub)

    def test_allowed_origin_never_falls_back_to_the_demo_key(self):
        for origins in ([ALLOWED_ORIGIN], ["*"]):
            with self.subTest(origins=origins):
                limiter.reset()
                stub = self.stub_upstream()
                with mock.patch.object(
                    settings, "SDS_API_KEY", DEMO_KEY
                ), mock.patch.object(settings, "CORS_ORIGINS", origins):
                    response = self.get_me({"Origin": ALLOWED_ORIGIN})

                self.assert_key_missing_without_upstream_call(response, stub)

    def test_key_in_query_string_is_ignored(self):
        stub = self.stub_upstream()

        response = self.get_me(
            params={"X-INV-MGR-API-KEY": API_KEY, "api_key": API_KEY}
        )

        self.assert_key_missing_without_upstream_call(response, stub)

    def test_sds_key_header_does_not_open_inv_mgr(self):
        stub = self.stub_upstream()

        response = self.get_me({"X-SDS-SEARCH-ACCESS-API-KEY": API_KEY})

        self.assert_key_missing_without_upstream_call(response, stub)

    def test_customer_key_is_sent_not_the_demo_key(self):
        stub = self.stub_upstream(httpx.Response(200, json=ME_UPSTREAM))

        with mock.patch.object(settings, "SDS_API_KEY", DEMO_KEY):
            self.get_me({**KEY_HEADER, "Origin": ALLOWED_ORIGIN})

        sent = dict(stub.requests[0].headers)
        self.assertEqual(sent["inv-mgr-api-key"], API_KEY)
        self.assertNotIn(DEMO_KEY, sent.values())


# (upstream status, upstream body, public status, public message, details)
MAPPING_CASES = [
    (401, _envelope("INV_MGR_API_KEY_MISSING"), 401, "KEY_MISSING", {}),
    (401, _envelope("INV_MGR_API_KEY_INVALID"), 401, "KEY_INVALID", {}),
    (
        403,
        _envelope("INV_MGR_API_PERSONAL_KEY_REQUIRED"),
        403,
        "PERSONAL_KEY_REQUIRED",
        {},
    ),
    (
        403,
        _envelope(
            "INV_MGR_API_KEY_INACTIVE",
            reason="suspended",
            suspended_reason="staff note",
        ),
        403,
        "KEY_INACTIVE",
        {"reason": "suspended"},
    ),
    (
        403,
        _envelope("INV_MGR_API_KEY_INACTIVE", reason="user_removed"),
        403,
        "KEY_INACTIVE",
        {"reason": "user_removed"},
    ),
    (
        403,
        _envelope("INV_MGR_API_KEY_INACTIVE", reason="user_moved"),
        403,
        "KEY_INACTIVE",
        {"reason": "user_moved"},
    ),
    (
        403,
        _envelope("INV_MGR_API_KEY_INACTIVE", reason="not-a-known-reason"),
        403,
        "KEY_INACTIVE",
        {},
    ),
    (
        400,
        _envelope("AUTHENTICATION_AUTH_IS_NOT_ACTIVE_BAD_REQUEST"),
        403,
        "KEY_INACTIVE",
        {"reason": "user_deactivated"},
    ),
    (
        403,
        _envelope("ACCOUNT_DEACTIVATED"),
        403,
        "KEY_INACTIVE",
        {"reason": "company_deactivated"},
    ),
    (
        403,
        _envelope("API_KEY_NOT_ACTIVE"),
        403,
        "KEY_INACTIVE",
        {"reason": "access_switched_off"},
    ),
    (403, _envelope("MCP_TRIAL_NOT_INCLUDED"), 403, "PLAN_REQUIRED", {}),
    (
        403,
        _envelope("SUBSCRIPTION_ACCESS_MCP_CHAT_AGENT_NOT_PERMISSION"),
        403,
        "PLAN_REQUIRED",
        {},
    ),
    (
        403,
        _envelope("INV_MGR_API_SUBSCRIPTION_REQUIRED"),
        403,
        "PLAN_REQUIRED",
        {},
    ),
    (403, _envelope("MCP_ROLE_NOT_PERMITTED"), 403, "FORBIDDEN", {}),
    (403, _envelope("INV_MGR_API_RC_RESTRICTED"), 403, "FORBIDDEN", {}),
    (403, _envelope("DEFAULT_NOT_PERMISSION"), 403, "FORBIDDEN", {}),
    (
        403,
        _envelope("INV_MGR_API_SCOPE_REQUIRED", required_scope="sds:read"),
        403,
        "SCOPE_REQUIRED",
        {"requiredScope": "sds:read"},
    ),
    (
        429,
        _envelope("INV_MGR_API_RATE_LIMITED", limit="key_minute"),
        429,
        "RATE_LIMITED",
        {"limit": "key_minute"},
    ),
    (
        503,
        _envelope("INV_MGR_API_RATE_LIMIT_UNAVAILABLE"),
        503,
        "UNAVAILABLE",
        {},
    ),
    (502, None, 503, "UNAVAILABLE", {}),
    (503, None, 503, "UNAVAILABLE", {}),
    (504, _envelope("DATABASE_UNAVAILABLE"), 503, "UNAVAILABLE", {}),
    (404, _envelope("DEFAULT_NOT_FOUND"), 404, "ID_NOT_FOUND", {}),
    (
        404,
        _envelope("DEFAULT_NOT_FOUND", ids=[11, 12]),
        404,
        "ID_NOT_FOUND",
        {"ids": [11, 12]},
    ),
    (404, {"detail": "Not found."}, 404, "ID_NOT_FOUND", {}),
    (
        400,
        _envelope("VALIDATION_ERROR", field="limit"),
        400,
        "INVALID_REQUEST",
        {"field": "limit"},
    ),
    (400, _envelope("VALIDATION_ERROR"), 400, "INVALID_REQUEST", {}),
    (409, _envelope("SOMETHING_NEW"), 409, "INVALID_REQUEST", {}),
    (403, _envelope("SOMETHING_NEW"), 403, "FORBIDDEN", {}),
    (401, {"detail": "Not authenticated."}, 401, "KEY_INVALID", {}),
    (500, _envelope("SOMETHING_NEW"), 503, "UNAVAILABLE", {}),
]


class ErrorMappingTest(InvMgrTestCase):
    def test_every_mapping_row(self):
        for (
            upstream_status,
            body,
            status_code,
            message,
            details,
        ) in MAPPING_CASES:
            with self.subTest(upstream=upstream_status, body=body):
                limiter.reset()
                self.stub_upstream(
                    httpx.Response(upstream_status, json=body)
                    if body is not None
                    else httpx.Response(upstream_status, text=LEAK)
                )

                response = self.get_me(KEY_HEADER)

                self.assertEqual(response.status_code, status_code)
                self.assertEqual(
                    response.json(), {"message": message, "details": details}
                )
                self.assertNotIn(LEAK, response.text)

    def test_retry_after_passes_through(self):
        for upstream_status, body in (
            (429, _envelope("INV_MGR_API_RATE_LIMITED", limit="heavy")),
            (503, _envelope("INV_MGR_API_RATE_LIMIT_UNAVAILABLE")),
            (503, None),
        ):
            with self.subTest(upstream=upstream_status, body=body):
                self.stub_upstream(
                    httpx.Response(
                        upstream_status,
                        json=body,
                        headers={"Retry-After": "37"},
                    )
                )

                response = self.get_me(KEY_HEADER)

                self.assertEqual(response.headers.get("Retry-After"), "37")

    def test_no_retry_after_on_other_errors(self):
        self.stub_upstream(
            httpx.Response(
                403,
                json=_envelope("INV_MGR_API_SCOPE_REQUIRED"),
                headers={"Retry-After": "37"},
            )
        )

        response = self.get_me(KEY_HEADER)

        self.assertNotIn("Retry-After", response.headers)

    def test_unmapped_code_is_logged_without_key_or_body(self):
        self.stub_upstream(
            httpx.Response(418, json=_envelope("BRAND_NEW_CODE"))
        )

        with self.assertLogs("app.exceptions.inv_mgr", "WARNING") as logs:
            response = self.get_me(KEY_HEADER)

        self.assertEqual(
            response.json(), {"message": "INVALID_REQUEST", "details": {}}
        )
        output = "\n".join(logs.output)
        self.assertIn("BRAND_NEW_CODE", output)
        self.assertNotIn(API_KEY, output)
        self.assertNotIn(LEAK, output)

    def test_timeout_and_connection_errors_are_unavailable(self):
        for error in (
            httpx.ReadTimeout("timed out"),
            httpx.ConnectError("refused"),
        ):
            with self.subTest(error=type(error).__name__):
                self.stub_upstream(error)

                response = self.get_me(KEY_HEADER)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json(), {"message": "UNAVAILABLE", "details": {}}
                )

    def test_non_json_success_is_unavailable(self):
        self.stub_upstream(httpx.Response(200, text="<html>"))

        response = self.get_me(KEY_HEADER)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["message"], "UNAVAILABLE")

    def test_bad_upstream_shape_does_not_leak(self):
        self.stub_upstream(httpx.Response(200, json={"user_id": "x"}))

        response = self.get_me(KEY_HEADER)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(), {"message": "UNAVAILABLE", "details": {}}
        )


async def _validation_probe(
    limit: int = Query(100),
    sds_id: SdsIdInput | None = Query(None, alias="sdsId"),
):
    return {"limit": limit, "sdsId": sds_id}


class ValidationAndHttpErrorTest(InvMgrTestCase):
    """Gateway-side errors: /inv-mgr/ gets the envelope, /sds/ is as
    before."""

    probe_path = "/inv-mgr/v1/_test-validation"

    @classmethod
    def setUpClass(cls):
        app.add_api_route(
            cls.probe_path, _validation_probe, include_in_schema=False
        )

    @classmethod
    def tearDownClass(cls):
        app.router.routes[:] = [
            route
            for route in app.router.routes
            if getattr(route, "path", None) != cls.probe_path
        ]

    def test_inv_mgr_validation_error_is_400_with_field(self):
        response = self.client.get(self.probe_path, params={"limit": "abc"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"message": "INVALID_REQUEST", "details": {"field": "limit"}},
        )

    def test_inv_mgr_bad_sds_id_is_404(self):
        foreign = Fernet(Fernet.generate_key()).encrypt(b"42").decode()
        for value in ("not-a-token", "42", foreign):
            with self.subTest(value=value):
                response = self.client.get(
                    self.probe_path, params={"sdsId": value}
                )

                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.json(),
                    {"message": "ID_NOT_FOUND", "details": {"ids": [value]}},
                )

    def test_inv_mgr_good_sds_id_reaches_the_route_as_int(self):
        token = encrypt_number(331, settings.SECRET_KEY).decode()

        response = self.client.get(self.probe_path, params={"sdsId": token})

        self.assertEqual(response.json(), {"limit": 100, "sdsId": 331})

    def test_inv_mgr_unknown_path_and_method_use_the_envelope(self):
        missing = self.client.get("/inv-mgr/v1/no-such-route")
        wrong_method = self.client.post("/inv-mgr/v1/me", headers=KEY_HEADER)

        self.assertEqual(missing.status_code, 404)
        self.assertEqual(
            missing.json(), {"message": "NOT_FOUND", "details": {}}
        )
        self.assertEqual(wrong_method.status_code, 405)
        self.assertEqual(
            wrong_method.json(), {"message": "INVALID_REQUEST", "details": {}}
        )

    def test_sds_validation_error_is_still_422(self):
        response = self.client.post(
            "/sds/details/",
            json="not-an-object",
            headers={"X-SDS-SEARCH-ACCESS-API-KEY": "k"},
        )

        self.assertEqual(response.status_code, 422)
        detail = response.json()["detail"]
        self.assertIsInstance(detail, list)
        self.assertEqual(detail[0]["loc"], ["body"])
        self.assertNotIn("message", response.json())

    def test_sds_http_errors_are_unchanged(self):
        no_key = self.client.post("/sds/details/", json={"pdf_md5": "a" * 32})
        bad_id = self.client.post(
            "/sds/details/",
            json={"sds_id": "not-a-token"},
            headers={"X-SDS-SEARCH-ACCESS-API-KEY": "k"},
        )
        missing = self.client.get("/sds/no-such-route/")

        self.assertEqual(no_key.status_code, 403)
        self.assertEqual(no_key.json(), {"detail": "Forbidden"})
        # The /sds answer, unchanged by this work.
        self.assertEqual(bad_id.status_code, 500)
        self.assertEqual(
            bad_id.json(),
            {"detail": "Internal Server Error: Decryption failed: "},
        )
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json(), {"detail": "Not Found"})


class FailedKeyIpLimitTest(InvMgrTestCase):
    ip = "203.0.113.7"
    other_ip = "198.51.100.9"

    def limit(self):
        return int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])

    def test_invalid_keys_trip_the_ip_limit_without_upstream_call(self):
        allowed = self.limit()
        stub = self.stub_upstream(
            *[
                httpx.Response(401, json=_envelope("INV_MGR_API_KEY_INVALID"))
                for _ in range(allowed)
            ],
            httpx.Response(200, json=ME_UPSTREAM),
        )
        bad = {"X-INV-MGR-API-KEY": "guess"}

        answers = [self.get_me(bad) for _ in range(allowed)]
        refused = self.get_me(bad)
        good_key_same_ip = self.get_me(KEY_HEADER)
        good_key_other_ip = self.get_me(KEY_HEADER, ip=self.other_ip)

        self.assertEqual([a.status_code for a in answers], [401] * allowed)
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(
            refused.json(),
            {"message": "RATE_LIMITED", "details": {"limit": "failed_key_ip"}},
        )
        self.assertGreater(int(refused.headers["Retry-After"]), 0)
        self.assertEqual(good_key_same_ip.status_code, 429)
        self.assertEqual(good_key_other_ip.status_code, 200)
        # upstream saw the failed guesses and the other IP's call only
        self.assertEqual(len(stub.requests), allowed + 1)

    def test_missing_keys_count_too(self):
        stub = self.stub_upstream()

        answers = [self.get_me() for _ in range(self.limit())]
        refused = self.get_me()

        self.assertEqual({a.status_code for a in answers}, {401})
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(stub.requests, [])

    def test_good_keys_are_not_ip_limited(self):
        calls = self.limit() * 2
        self.stub_upstream(
            *[httpx.Response(200, json=ME_UPSTREAM) for _ in range(calls)]
        )

        answers = [self.get_me(KEY_HEADER) for _ in range(calls)]

        self.assertEqual({a.status_code for a in answers}, {200})

    def test_other_errors_do_not_count(self):
        calls = self.limit() * 2
        self.stub_upstream(
            *[
                httpx.Response(403, json=_envelope("MCP_ROLE_NOT_PERMITTED"))
                for _ in range(calls)
            ]
        )

        answers = [self.get_me(KEY_HEADER) for _ in range(calls)]

        self.assertEqual({a.status_code for a in answers}, {403})

    def test_limit_value_is_a_setting(self):
        stub = self.stub_upstream()

        with mock.patch.object(
            settings, "INV_MGR_FAILED_KEY_RATE_LIMIT", "1/minute"
        ):
            first = self.get_me()
            second = self.get_me()

        self.assertEqual(first.status_code, 401)
        self.assertEqual(second.status_code, 429)
        self.assertEqual(stub.requests, [])

    def test_inv_mgr_header_does_not_lift_the_sds_ip_limit(self):
        def answer(request):
            return httpx.Response(200, json={"id": 1})

        SDSAPIClient._client_registry[DEMO_KEY] = httpx.AsyncClient(
            base_url=settings.SDS_API_URL,
            transport=httpx.MockTransport(answer),
        )
        headers = {
            "X-Real-IP": self.ip,
            "Origin": ALLOWED_ORIGIN,
            "X-INV-MGR-API-KEY": API_KEY,
        }
        try:
            with mock.patch.object(settings, "SDS_API_KEY", DEMO_KEY):
                codes = [
                    self.client.post(
                        "/sds/details/",
                        json={"pdf_md5": "a" * 32},
                        headers=headers,
                    ).status_code
                    for _ in range(6)
                ]
        finally:
            SDSAPIClient._client_registry.pop(DEMO_KEY, None)

        self.assertEqual(codes, [200] * 5 + [429])


class OpenAPITest(InvMgrTestCase):
    def test_me_is_documented_under_inv_mgr_api(self):
        schema = self.client.get("/openapi.json").json()

        operation = schema["paths"]["/inv-mgr/v1/me"]["get"]
        self.assertEqual(operation["tags"], ["INV MGR API"])
        self.assertEqual(operation["security"], [{"InvMgrApiKey": []}])
        self.assertEqual(
            schema["components"]["securitySchemes"]["InvMgrApiKey"],
            {
                "type": "apiKey",
                "in": "header",
                "name": "X-INV-MGR-API-KEY",
                "description": "Your personal INV MGR API key.",
            },
        )
        for code in ("400", "401", "403", "429", "503"):
            self.assertEqual(
                operation["responses"][code]["content"]["application/json"][
                    "schema"
                ],
                {"$ref": "#/components/schemas/InvMgrErrorSchema"},
            )
        example = operation["responses"]["200"]["content"]["application/json"][
            "example"
        ]
        self.assertEqual(set(example), set(ME_PUBLIC))
        self.assertEqual(
            [tag["name"] for tag in schema["tags"]],
            ["SDS Database API", "INV MGR API"],
        )

    def test_every_sds_route_is_still_listed(self):
        schema = self.client.get("/openapi.json").json()

        expected = {
            "/sds/details/",
            "/sds/get-dif-language-versions/",
            "/sds/multipleDetails/",
            "/sds/search/",
            "/sds/newRevisionInfo/",
            "/sds/multipleNewRevisionInfo/",
            "/sds/upload/",
            "/sds/getExtractionStatus/",
            "/sds/supplierSearch/",
            "/sds/supplierImport/",
            "/sds/safetyInformationSummary/",
        }
        self.assertEqual(expected, {route.path for route in sds_router.routes})
        for path in expected:
            with self.subTest(path=path):
                for operation in schema["paths"][path].values():
                    self.assertEqual(operation["tags"], ["SDS Database API"])
        self.assertEqual(
            schema["components"]["securitySchemes"]["APIKeyHeader"]["name"],
            "X-SDS-SEARCH-ACCESS-API-KEY",
        )


class SdsIdTypeTest(unittest.TestCase):
    class Out(BaseModel):
        sds_id: OpaqueSdsId

    class In(BaseModel):
        sds_id: SdsIdInput

    def test_integer_goes_out_as_a_token_that_decrypts_back(self):
        token = self.Out(sds_id=285382).sds_id

        self.assertIsInstance(token, str)
        self.assertNotIn("285382", token)
        self.assertEqual(
            decrypt_to_number(token.encode(), settings.SECRET_KEY), 285382
        )

    def test_numeric_string_from_upstream_is_refused(self):
        # Only an integer is an SDS id on the way out.
        with self.assertRaises(ValidationError):
            self.Out(sds_id="285382")

    def test_validating_twice_keeps_the_token(self):
        token = self.Out(sds_id=7).sds_id

        self.assertEqual(self.Out(sds_id=token).sds_id, token)

    def test_token_comes_in_as_the_integer(self):
        token = self.Out(sds_id=285382).sds_id

        self.assertEqual(self.In(sds_id=token).sds_id, 285382)

    def test_bad_foreign_or_plain_ids_are_id_not_found(self):
        foreign = Fernet(Fernet.generate_key()).encrypt(b"42").decode()
        for value in ("garbage", "42", 42, foreign, ""):
            with self.subTest(value=value):
                with self.assertRaises(InvMgrAPIError) as raised:
                    self.In(sds_id=value)

                self.assertEqual(raised.exception.status_code, 404)
                self.assertEqual(raised.exception.message, "ID_NOT_FOUND")

    def test_list_envelope_uses_camel_case(self):
        page = InvMgrListSchema[MeSchema](
            items=[ME_UPSTREAM], total_count=1, has_more=False
        )

        self.assertEqual(
            page.dict(by_alias=True),
            {
                "items": [ME_PUBLIC],
                "totalCount": 1,
                "hasMore": False,
                "nextCursor": None,
            },
        )


if __name__ == "__main__":
    unittest.main()
