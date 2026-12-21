"""Fourth review fixes of the INV MGR API gateway (DIMA-11408).

1. POST /product-lists proves the key before it reads the body, checks
   the length before it keeps a chunk, and checks each row once.
2. The product list goes upstream as compact UTF-8 JSON, never larger
   than what was received; an upstream 413 is the gateway's own
   over-size answer.
3. Unknown query parameters and unknown body fields are refused on every
   operation.
4. After a write that is not safe to repeat was sent, a lost answer is
   504 UPSTREAM_TIMEOUT (outcome unknown), never a retryable 503.
5. `downloadLink` is built from PUBLIC_BASE_URL only (local hosts aside).
6. SDS ids, `requiredScope`, `resetsAt` and `Retry-After` pass only in
   their documented shape.

sdsadmin is an httpx MockTransport, as in test_inv_mgr_routes.
"""

import asyncio
import json
import unittest
from unittest import mock

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base
from tests import test_inv_mgr_library_routes as library
from tests import test_inv_mgr_product_list_upload_routes as product_lists
from tests import test_inv_mgr_sds_request_write_routes as requests
from tests import test_inv_mgr_upload_routes as upload
from tests import test_inv_mgr_write_routes as writes

import httpx  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from app.api import inv_mgr  # noqa: E402
from app.core.config import Settings, settings  # noqa: E402
from app.exceptions.inv_mgr import error_from_upstream  # noqa: E402
from app.main import InvMgrLargeRequestLimit, app  # noqa: E402
from app.schemas.inv_mgr import (  # noqa: E402
    OpaqueSdsId,
    ProductListUploadRowSchema,
)

# isort: on

_envelope = base._envelope
_sent = writes._sent
LIMIT = int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])
UPLOAD_ID = upload.UPLOAD_ID
TIMEOUT_ANSWER = {"message": "UPSTREAM_TIMEOUT", "details": {}}
UNAVAILABLE_ANSWER = {"message": "UNAVAILABLE", "details": {}}
BODY_TOO_LARGE = {"message": "INVALID_REQUEST", "details": {"field": "body"}}
PATH_VALUES = {
    "{id}": "5501",
    "{token}": library.FILE_TOKEN,
    "{uploadId}": UPLOAD_ID,
}


def _invalid(field):
    return {"message": "INVALID_REQUEST", "details": {"field": field}}


def _operations():
    """Every INV MGR API operation: (method, concrete path, OpenAPI
    operation)."""
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith("/inv-mgr/"):
            continue
        concrete = path[len("/inv-mgr/v1/") :]
        for placeholder, value in PATH_VALUES.items():
            concrete = concrete.replace(placeholder, value)
        for method, operation in operations.items():
            yield method.upper(), concrete, operation


def _json_example(operation):
    content = operation.get("requestBody", {}).get("content", {})
    return content.get("application/json", {}).get("example")


class FixTestCase(writes.WriteRouteTestCase):
    def setUp(self):
        super().setUp()
        upload.remember_good_key()


# 1. POST /product-lists: the key before the body.
class ProductListKeyFirstTest(FixTestCase):
    ip = "198.51.100.201"
    KEY = {"X-INV-MGR-API-KEY": "never-seen-key"}

    def post_tracking_reads(self, body=None):
        real = inv_mgr._read_body
        with mock.patch.object(
            inv_mgr, "_read_body", side_effect=real
        ) as reader:
            response = self.call(
                "POST",
                product_lists.UPLOAD,
                json=body or product_lists.BODY,
                headers=self.KEY,
            )
        return response, reader.called

    def test_made_up_key_is_counted_and_its_body_never_read(self):
        stub = self.stub_upstream(
            *[
                httpx.Response(401, json=_envelope("INV_MGR_API_KEY_INVALID"))
                for _ in range(LIMIT)
            ]
        )

        codes = []
        for _ in range(LIMIT + 2):
            response, read = self.post_tracking_reads({"bad": 1})
            codes.append(response.status_code)
            self.assertFalse(read)

        self.assertEqual(codes, [401] * LIMIT + [429] * 2)
        self.assertEqual(len(stub.requests), LIMIT)
        for request in stub.requests:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.path, library.UPSTREAM_PATH + "me/")

    def test_working_key_is_proven_once_then_remembered(self):
        stub = self.stub_upstream(
            httpx.Response(200, json=base.ME_UPSTREAM),
            httpx.Response(202, json=product_lists.CREATED_UPSTREAM),
            httpx.Response(202, json=product_lists.CREATED_UPSTREAM),
        )

        first, read = self.post_tracking_reads()
        second, _ = self.post_tracking_reads()

        self.assertEqual((first.status_code, second.status_code), (202, 202))
        self.assertTrue(read)
        self.assertEqual(
            [(r.method, r.url.path) for r in stub.requests],
            [
                ("GET", library.UPSTREAM_PATH + "me/"),
                ("POST", library.UPSTREAM_PATH + "product-lists/"),
                ("POST", library.UPSTREAM_PATH + "product-lists/"),
            ],
        )

    def test_declared_length_over_the_cap_is_refused_before_the_proof(self):
        stub = self.stub_upstream()

        with mock.patch.object(
            settings, "INV_MGR_MAX_PRODUCT_LIST_BODY_BYTES", 100
        ):
            response = self.call(
                "POST",
                product_lists.UPLOAD,
                content=b"{" + b" " * 200 + b"}",
                headers={**self.KEY, "Content-Type": "application/json"},
            )

        self.assertEqual(response.json(), BODY_TOO_LARGE)
        self.assertEqual(stub.requests, [])


class BodyReaderTest(FixTestCase):
    def test_a_chunk_over_the_cap_is_never_kept(self):
        kept = []

        class Recording(bytearray):
            def __iadd__(self, chunk):
                result = super().__iadd__(chunk)
                kept.append(len(result))
                return result

        class FakeRequest:
            headers = {}

            async def stream(self):
                yield b"a" * 60
                yield b"b" * 60

        import asyncio

        with mock.patch.object(
            inv_mgr, "bytearray", Recording, create=True
        ), self.assertRaises(inv_mgr.InvMgrAPIError):
            asyncio.run(inv_mgr._read_body(FakeRequest(), 100))

        self.assertEqual(kept, [60])

    def test_each_row_is_checked_once(self):
        rows = [product_lists._row(productName=f"P{n}") for n in range(5)]
        self.stub_upstream(
            httpx.Response(202, json=product_lists.CREATED_UPSTREAM)
        )
        real_init = ProductListUploadRowSchema.__init__
        built = []

        def init(row, **fields):
            built.append(fields)
            real_init(row, **fields)

        with mock.patch.object(ProductListUploadRowSchema, "__init__", init):
            response = self.call(
                "POST",
                product_lists.UPLOAD,
                json={"locationId": 3, "rows": rows},
            )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(len(built), len(rows))


# 2. The forwarded list is compact and never larger than received.
class CompactProductListTest(FixTestCase):
    def test_forwarded_body_is_compact_utf8(self):
        stub = self.stub_upstream(
            httpx.Response(202, json=product_lists.CREATED_UPSTREAM)
        )
        received = (
            '{ "locationId" : 12 ,\n "rows" : [ { "productName" : '
            '"\\u00c5se \\u2013 l\\u00f8sning", "supplier" : "Blå AS" '
            "} ] }"
        ).encode()

        response = self.call(
            "POST",
            product_lists.UPLOAD,
            content=received,
            headers={"Content-Type": "application/json"},
        )

        self.assertEqual(response.status_code, 202)
        (request,) = stub.requests
        self.assertEqual(request.headers["Content-Type"], "application/json")
        expected = json.dumps(
            {
                "location_id": 12,
                "rows": [
                    {
                        "product_name": "Åse – løsning",
                        "supplier": "Blå AS",
                    }
                ],
            },
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        self.assertEqual(request.content, expected)
        self.assertLessEqual(len(request.content), len(received))

    def test_text_that_is_not_valid_unicode_is_400(self):
        stub = self.stub_upstream()

        response = self.call(
            "POST",
            product_lists.UPLOAD,
            content=b'{"locationId": 1, "rows": [{"productName": "\\ud800",'
            b' "supplier": "x"}]}',
            headers={"Content-Type": "application/json"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["message"], "INVALID_REQUEST")
        self.assertEqual(stub.requests, [])

    def test_upstream_413_is_the_over_size_answer(self):
        for answer in (
            httpx.Response(413, content=b"<html>413</html>"),
            httpx.Response(413, json=_envelope("REQUEST_TOO_LARGE")),
            httpx.Response(413, content=b""),
        ):
            with self.subTest(body=answer.content[:20]):
                self.stub_upstream(answer)

                response = self.call(
                    "POST", product_lists.UPLOAD, json=product_lists.BODY
                )

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), BODY_TOO_LARGE)

    def test_other_writes_still_send_their_json_as_before(self):
        stub = self.stub_upstream(
            httpx.Response(201, json=writes.LOCATION_UPSTREAM)
        )

        self.call("POST", "locations", json={"name": "Room 2"})

        self.assertEqual(_sent(stub.requests[0]), {"name": "Room 2"})


# 3. Unknown query parameters and body fields, on every operation.
class UnknownInputTest(FixTestCase):
    def test_every_operation_refuses_an_unknown_query_parameter(self):
        operations = list(_operations())
        self.assertEqual(len(operations), 33)
        for method, path, operation in operations:
            with self.subTest(method=method, path=path):
                stub = self.stub_upstream()
                kwargs = {}
                example = _json_example(operation)
                if example is not None:
                    kwargs["json"] = example

                response = self.call(
                    method, path, params={"zzExtra": "1"}, **kwargs
                )

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), _invalid("zzExtra"))
                self.assertEqual(stub.requests, [])

    def test_every_object_body_refuses_an_unknown_field(self):
        checked = 0
        for method, path, operation in _operations():
            example = _json_example(operation)
            if example is None:
                continue
            bodies = [{**example, "zzExtra": 1}]
            if isinstance(example.get("rows"), list):
                rows = [{**example["rows"][0], "zzExtra": 1}]
                bodies.append({**example, "rows": rows})
            for body in bodies:
                with self.subTest(method=method, path=path, body=body):
                    stub = self.stub_upstream()

                    response = self.call(method, path, json=body)

                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        response.json()["message"], "INVALID_REQUEST"
                    )
                    self.assertEqual(
                        response.json()["details"]["field"], "zzExtra"
                    )
                    self.assertEqual(stub.requests, [])
                    checked += 1
        # The 15 operations with a JSON body, plus the rows of the list.
        self.assertEqual(checked, 16)

    def test_body_less_writes_refuse_any_field(self):
        for path in ("products/5501/archive", "products/5501/restore"):
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.call("POST", path, json={"zzExtra": 1})

                self.assertEqual(response.json(), _invalid("zzExtra"))
                self.assertEqual(stub.requests, [])

    def test_products_sds_refuses_a_field_next_to_ids(self):
        stub = self.stub_upstream()

        response = self.call(
            "POST", "products/sds", json={"ids": [5501], "idz": [1]}
        )

        self.assertEqual(response.json(), _invalid("idz"))
        self.assertEqual(stub.requests, [])

    def test_the_key_is_still_checked_first(self):
        stub = self.stub_upstream()

        response = self.client.post(
            "/inv-mgr/v1/locations?zzExtra=1",
            json={"name": "Room 2"},
            headers={"X-Real-IP": "198.51.100.230"},
        )

        self.assertEqual(response.json()["message"], "KEY_MISSING")
        self.assertEqual(stub.requests, [])


# 4. A lost answer after a write that is not safe to repeat.
LOST_AFTER_SENDING = (
    httpx.ReadTimeout("slow"),
    httpx.ReadError("reset"),
    httpx.RemoteProtocolError("closed without an answer"),
)
NOT_SENT = (
    httpx.ConnectError("refused"),
    httpx.ConnectTimeout("down"),
    httpx.PoolTimeout("busy"),
    httpx.WriteTimeout("stuck"),
)


class OutcomeUnknownTest(FixTestCase):
    def not_repeatable(self):
        return (
            (
                "sds-requests",
                lambda: self.call(
                    "POST", requests.CREATE, json=requests.CREATE_BODY
                ),
            ),
            (
                "product-lists",
                lambda: self.call(
                    "POST", product_lists.UPLOAD, json=product_lists.BODY
                ),
            ),
            (
                "by-pdf",
                lambda: self.call(
                    "POST",
                    "products/by-pdf",
                    files={"file": ("a.pdf", upload.PDF, "application/pdf")},
                    data={"locationId": "12"},
                ),
            ),
        )

    def test_failure_after_sending_is_upstream_timeout(self):
        for name, send in self.not_repeatable():
            for failure in LOST_AFTER_SENDING:
                with self.subTest(route=name, failure=type(failure).__name__):
                    stub = self.stub_upstream(failure)

                    response = send()

                    self.assertEqual(response.status_code, 504)
                    self.assertEqual(response.json(), TIMEOUT_ANSWER)
                    self.assertEqual(len(stub.requests), 1)

    def test_failure_before_sending_stays_unavailable(self):
        for name, send in self.not_repeatable():
            for failure in NOT_SENT:
                with self.subTest(route=name, failure=type(failure).__name__):
                    self.stub_upstream(failure)

                    response = send()

                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.json(), UNAVAILABLE_ANSWER)

    def test_repeatable_writes_and_reads_stay_unavailable(self):
        for method, path, body in (
            ("POST", "locations", {"name": "Room 2"}),
            ("POST", "products/5501/move", {"locationId": 14}),
            ("GET", "products", None),
        ):
            for failure in LOST_AFTER_SENDING[1:]:
                with self.subTest(path=path, failure=type(failure).__name__):
                    self.stub_upstream(failure)

                    response = self.call(method, path, json=body)

                    self.assertEqual(response.status_code, 503)

    def test_by_pdf_documents_the_504(self):
        operation = app.openapi()["paths"]["/inv-mgr/v1/products/by-pdf"]
        self.assertIn("504", operation["post"]["responses"])


# 5. downloadLink only from the configured origin.
class DownloadLinkOriginTest(FixTestCase):
    def post_sds(self, headers):
        return self.call(
            "POST", "products/sds", json={"ids": [5501]}, headers=headers
        )

    def test_configured_origin_wins_over_any_request_host(self):
        for headers in (
            {"Host": "evil.example"},
            {"X-Forwarded-Host": "evil.example"},
            {"Host": "evil.example", "X-Forwarded-Host": "evil.example"},
        ):
            with self.subTest(headers=headers):
                self.stub_upstream(
                    httpx.Response(200, json=library.SDS_UPSTREAM)
                )

                with mock.patch.object(
                    settings, "PUBLIC_BASE_URL", "https://api.example.test"
                ):
                    response = self.post_sds(headers)

                self.assertEqual(
                    response.json()[0]["downloadLink"],
                    "https://api.example.test/inv-mgr/v1/files/"
                    + library.FILE_TOKEN,
                )
                self.assertNotIn("evil", response.text)

    def test_empty_setting_on_a_public_host_is_unavailable(self):
        for headers in (
            {"Host": "api.example.test"},
            {"Host": "evil.example", "X-Forwarded-Host": "evil.example"},
        ):
            with self.subTest(headers=headers):
                stub = self.stub_upstream()

                with mock.patch.object(
                    settings, "PUBLIC_BASE_URL", ""
                ), self.assertLogs("app.api.inv_mgr", "ERROR") as logs:
                    response = self.post_sds(headers)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), UNAVAILABLE_ANSWER)
                self.assertNotIn("evil", response.text)
                self.assertIn("PUBLIC_BASE_URL", "\n".join(logs.output))
                self.assertEqual(stub.requests, [])

    def test_empty_setting_on_a_local_host_keeps_that_host(self):
        for host, expected in (
            ("localhost:8003", "http://localhost:8003"),
            ("127.0.0.1:8003", "http://127.0.0.1:8003"),
            ("testserver", "http://testserver"),
        ):
            with self.subTest(host=host):
                self.stub_upstream(
                    httpx.Response(200, json=library.SDS_UPSTREAM)
                )

                with mock.patch.object(settings, "PUBLIC_BASE_URL", ""):
                    response = self.post_sds(
                        {"Host": host, "X-Forwarded-Host": "evil.example"}
                    )

                self.assertEqual(
                    response.json()[0]["downloadLink"],
                    f"{expected}/inv-mgr/v1/files/{library.FILE_TOKEN}",
                )

    def test_setting_must_be_an_https_origin(self):
        for value in (
            "https://api.example.test",
            "https://api.example.test/",
            "https://api.example.test:8443",
            "http://localhost:8003",
            "http://127.0.0.1:8003",
            "",
        ):
            with self.subTest(value=value):
                Settings(PUBLIC_BASE_URL=value)
        for value in (
            "http://api.example.test",
            "api.example.test",
            "https://api.example.test/inv-mgr",
            "https://api.example.test?x=1",
            "https://user@api.example.test",
            "ftp://api.example.test",
        ):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                Settings(PUBLIC_BASE_URL=value)


# 6. Upstream strings in their documented shape only.
class UpstreamShapeTest(FixTestCase):
    def test_sds_id_must_be_a_positive_integer(self):
        token = OpaqueSdsId.validate(285382)
        self.assertIsInstance(token, OpaqueSdsId)
        # A token this gateway made passes the response model again.
        self.assertIs(OpaqueSdsId.validate(token), token)
        for value in ("abc", "285382", "", True, 0, -1, 1.5, None, [1]):
            with self.subTest(value=value), self.assertRaises(TypeError):
                OpaqueSdsId.validate(value)

    def test_a_product_with_a_text_sds_id_is_unavailable(self):
        item = {**library.PRODUCTS_UPSTREAM["items"][0], "sds_id": "LEAK-1"}
        self.stub_upstream(
            httpx.Response(
                200, json={**library.PRODUCTS_UPSTREAM, "items": [item]}
            )
        )

        response = self.call("GET", "products")

        self.assertEqual(response.status_code, 503)
        self.assertNotIn("LEAK-1", response.text)

    def test_required_scope_passes_only_as_a_scope_name(self):
        for value, expected in (
            ("product:write", {"requiredScope": "product:write"}),
            (
                "risk_assessments:read",
                {"requiredScope": "risk_assessments:read"},
            ),
            ("Traceback: boom", {}),
            ("product:write; drop", {}),
            ("x" * 200 + ":read", {}),
            (7, {}),
        ):
            with self.subTest(value=value):
                error = error_from_upstream(
                    403,
                    _envelope(
                        "INV_MGR_API_SCOPE_REQUIRED", required_scope=value
                    ),
                    None,
                )
                self.assertEqual(error.details, expected)

    def test_resets_at_passes_only_as_a_timestamp(self):
        for value, expected in (
            ("2027-01-01T00:00:00Z", "2027-01-01T00:00:00Z"),
            (
                "2026-12-20T08:15:30.123456+00:00",
                "2026-12-20T08:15:30.123456+00:00",
            ),
            ("soon, see logs", None),
            ("2027-01-01T00:00:00Z <b>", None),
        ):
            with self.subTest(value=value):
                quota = error_from_upstream(
                    403,
                    _envelope("MCP_ADD_SDS_LIMIT_EXCEEDED", resets_at=value),
                    None,
                )
                search = error_from_upstream(
                    409,
                    _envelope(
                        "INV_MGR_API_SEARCH_QUOTA_EXCEEDED",
                        resets_at=value,
                        limit=5,
                    ),
                    None,
                )
                self.assertEqual(quota.details["resetsAt"], expected)
                self.assertEqual(search.details["resetsAt"], expected)

    def test_retry_after_is_a_bounded_number_of_seconds(self):
        for value, expected in (
            ("30", "30"),
            ("0", "0"),
            ("86400", "86400"),
            ("999999999", "86400"),
            ("-1", None),
            ("1.5", None),
            ("Wed, 21 Oct 2026 07:28:00 GMT", None),
            ("30\r\nX-Evil: 1", None),
            ("٣", None),
            ("", None),
            (None, None),
        ):
            with self.subTest(value=value):
                error = error_from_upstream(
                    429, _envelope("INV_MGR_API_RATE_LIMITED"), value
                )
                self.assertEqual(error.retry_after, expected)

    def test_retry_after_reaches_the_client_only_when_valid(self):
        for value, expected in (("12", "12"), ("later", None)):
            with self.subTest(value=value):
                self.stub_upstream(
                    httpx.Response(
                        429,
                        json=_envelope(
                            "INV_MGR_API_RATE_LIMITED", limit="heavy"
                        ),
                        headers={"Retry-After": value},
                    )
                )

                response = self.call("GET", "products")

                self.assertEqual(response.status_code, 429)
                self.assertEqual(response.headers.get("Retry-After"), expected)


class LargeRequestLimitTest(unittest.IsolatedAsyncioTestCase):
    async def test_simultaneous_large_requests_hold_slots_until_response_finishes(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def upstream(scope, receive, send):
            calls.append(scope["path"])
            if len(calls) == 2:
                entered.set()
            await release.wait()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        async def call(middleware, path):
            messages = []
            async def receive():
                return {"type": "http.disconnect"}
            async def send(message):
                messages.append(message)
            await middleware({"type": "http", "method": "POST", "path": path}, receive, send)
            return messages[0]

        with mock.patch.object(settings, "INV_MGR_LARGE_REQUESTS_PER_PROCESS", 2):
            middleware = InvMgrLargeRequestLimit(upstream)
        first = asyncio.create_task(call(middleware, "/inv-mgr/v1/products/sds"))
        second = asyncio.create_task(call(middleware, "/inv-mgr/v1/product-lists"))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            busy = await call(middleware, "/inv-mgr/v1/products/by-pdf/")
            self.assertEqual(busy["status"], 503)
            self.assertIn((b"retry-after", b"1"), busy["headers"])
            self.assertEqual(len(calls), 2)
        finally:
            release.set()
            await asyncio.gather(first, second)
        self.assertEqual((await call(middleware, "/inv-mgr/v1/products/by-pdf"))["status"], 200)
