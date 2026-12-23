"""Contract tests of the INV MGR API routes of slice 3b, part 2
(DIMA-11408): POST /products/by-url, POST /products/by-pdf and GET
/products/uploads/{uploadId}.

Upstream requests, answers and error codes are those of the plan section
"sdsadmin responses (slice 3b, part 2)" and sdsadmin's
inv_mgr_api/upload_views.py. sdsadmin is an httpx MockTransport, as in
test_inv_mgr_routes.
"""

import copy
import json
import logging
import time
from email.parser import BytesParser
from email.policy import HTTP
from unittest import mock

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base
from tests import test_inv_mgr_library_routes as library
from tests import test_inv_mgr_write_routes as writes

import anyio  # noqa: E402
import httpx  # noqa: E402

from app import throttling  # noqa: E402
from app.core.config import Settings, settings  # noqa: E402
from app.main import app  # noqa: E402

# isort: on

LEAK = base.LEAK
_envelope = base._envelope
_sds_id = library._sds_id
_sent = writes._sent

UPLOAD_ID = "3f0c2a9e-7b1d-4c55-9a2e-5d8f1b6c4e21"
PDF = b"%PDF-1.7\n\x00\xff\xfe binary \r\n--not-a-boundary\r\n%%EOF\n"
PRODUCT_UPSTREAM = copy.deepcopy(writes.PRODUCT_UPSTREAM)
RAW_SDS_IDS = ("285382", "391204")


def _status(**changes):
    """An upstream status body (snake_case), processing by default."""
    return {
        "upload_id": UPLOAD_ID,
        "status": "processing",
        "progress": 0,
        "product": None,
        "already_in_location": False,
        "pending_approval": False,
        "reason": None,
        "resets_at": None,
        **changes,
    }


PROCESSING_PUBLIC = {
    "uploadId": UPLOAD_ID,
    "status": "processing",
    "progress": 0,
    "product": None,
    "alreadyInLocation": False,
    "pendingApproval": False,
    "reason": None,
    "resetsAt": None,
}
FAILED_REASONS = (
    "plan_limit_reached",
    "archived_in_location",
    "not_an_sds",
    "no_text_detected",
    "quota_exceeded",
    "busy",
    "extraction_failed",
)


def _parts(request):
    """The multipart parts of an upstream request: {name: [(filename,
    content type, bytes)]}."""
    raw = (
        b"Content-Type: "
        + request.headers["Content-Type"].encode()
        + b"\r\n\r\n"
        + request.content
    )
    message = BytesParser(policy=HTTP).parsebytes(raw)
    parts = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        parts.setdefault(name, []).append(
            (
                part.get_filename(),
                part.get_content_type(),
                part.get_payload(decode=True),
            )
        )
    return parts


def remember_good_key(api_key=base.API_KEY):
    """Marks a key as recently working in the failed-key store, as a
    successful call does: by-pdf then skips its `GET me/` proof."""
    item = throttling.failed_key_limit()
    key = throttling.counter_key(item, "good", throttling.key_digest(api_key))
    throttling.limiter.limiter.storage.incr(key, item.get_expiry(), 1)


class UploadRouteTestCase(writes.WriteRouteTestCase):
    def setUp(self):
        super().setUp()
        # The test key has worked: no `GET me/` before a by-pdf call.
        # UnprovenKeyByPdfTest covers a key that has not.
        remember_good_key()

    def by_url(self, body, **kwargs):
        return self.call("POST", "products/by-url", json=body, **kwargs)

    def by_pdf(self, files=None, data=None, **kwargs):
        if files is None:
            files = {"file": ("label.pdf", PDF, "image/png")}
        if data is None:
            data = {"locationId": "12"}
        return self.call(
            "POST", "products/by-pdf", files=files, data=data, **kwargs
        )

    def assert_no_leak(self, response):
        self.assertNotIn(LEAK, response.text)
        for raw in RAW_SDS_IDS:
            self.assertNotIn(raw, response.text)
        self.assertNotIn("upstream.test", response.text)
        self.assertNotIn("inv-mgr-api", response.text)

    def assert_invalid(self, response, stub, details):
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"message": "INVALID_REQUEST", "details": details}
        )
        self.assertEqual(stub.requests, [])


class ByUrlRouteTest(UploadRouteTestCase):
    def test_upstream_call_and_202(self):
        stub = self.stub_upstream(httpx.Response(202, json=_status()))

        response = self.by_url(
            {"url": "https://www.example.com/a.pdf", "locationId": 12}
        )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), PROCESSING_PUBLIC)
        (upstream,) = stub.requests
        self.assert_upstream(upstream, "POST", "products/by-url/")
        self.assertEqual(
            _sent(upstream),
            {"url": "https://www.example.com/a.pdf", "location_id": 12},
        )
        self.assertEqual(upstream.headers["Content-Type"], "application/json")
        self.assertNotIn("Cookie", upstream.headers)

    def test_waits_longer_than_sdsadmin_can_take(self):
        stub = self.stub_upstream(httpx.Response(202, json=_status()))

        self.by_url({"url": "https://x.example/a.pdf", "locationId": 12})

        timeout = stub.requests[0].extensions["timeout"]
        self.assertEqual(timeout["read"], settings.INV_MGR_BY_URL_TIMEOUT)
        # The default stays above the longest time the backend may take.
        self.assertEqual(
            Settings.__fields__["INV_MGR_BY_URL_TIMEOUT"].default, 130
        )
        self.assertGreater(settings.INV_MGR_BY_URL_TIMEOUT, 120)

    def test_other_routes_keep_the_normal_timeout(self):
        stub = self.stub_upstream(httpx.Response(202, json=_status()))

        self.by_pdf()

        timeout = stub.requests[0].extensions["timeout"]
        self.assertEqual(timeout["read"], settings.SDS_API_TIMEOUT)

    def test_url_is_trimmed_and_capped_at_2048(self):
        url = "https://x.example/" + "a" * (2048 - len("https://x.example/"))
        stub = self.stub_upstream(httpx.Response(202, json=_status()))

        response = self.by_url({"url": f"  {url} ", "locationId": 12})

        self.assertEqual(response.status_code, 202)
        self.assertEqual(_sent(stub.requests[0])["url"], url)

        stub = self.stub_upstream()
        response = self.by_url({"url": url + "a", "locationId": 12})
        self.assert_invalid(response, stub, {"field": "url"})

    def test_strict_body(self):
        url = "https://x.example/a.pdf"
        for body, field in (
            ({"url": url, "locationId": 12, "private": True}, "private"),
            ({"url": url, "location_id": 12}, "location_id"),
            ({"locationId": 12}, "url"),
            ({"url": url}, "locationId"),
            ({"url": 5, "locationId": 12}, "url"),
            ({"url": None, "locationId": 12}, "url"),
            ({"url": url, "locationId": "12"}, "locationId"),
            ({"url": url, "locationId": True}, "locationId"),
            ([url], "body"),
        ):
            with self.subTest(body=body):
                stub = self.stub_upstream()

                response = self.by_url(body)

                self.assert_invalid(response, stub, {"field": field})

    def test_json_body_cap_applies(self):
        stub = self.stub_upstream()
        big = "https://x.example/" + "a" * settings.INV_MGR_MAX_JSON_BODY_BYTES

        response = self.by_url({"url": big, "locationId": 12})

        self.assert_invalid(response, stub, {"field": "body"})

    def test_gateway_does_not_judge_the_url(self):
        # Scheme and address are sdsadmin's checks.
        for url in ("ftp://x.example/a.pdf", "http://10.0.0.1/a.pdf", ""):
            with self.subTest(url=url):
                stub = self.stub_upstream(httpx.Response(202, json=_status()))

                self.by_url({"url": url, "locationId": 12})

                self.assertEqual(len(stub.requests), 1)


class ByPdfRouteTest(UploadRouteTestCase):
    def test_upstream_multipart_and_202(self):
        stub = self.stub_upstream(httpx.Response(202, json=_status()))

        response = self.by_pdf(
            files={"file": ("../../etc/My SDS.pdf", PDF, "text/html")},
            data={"locationId": "0012"},
        )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), PROCESSING_PUBLIC)
        (upstream,) = stub.requests
        self.assert_upstream(upstream, "POST", "products/by-pdf/")
        self.assertTrue(
            upstream.headers["Content-Type"].startswith("multipart/form-data")
        )
        parts = _parts(upstream)
        self.assertEqual(set(parts), {"file", "location_id"})
        # A neutral name and type: the client's are never sent.
        self.assertEqual(parts["file"], [("SDS.pdf", "application/pdf", PDF)])
        (location,) = parts["location_id"]
        self.assertEqual(location[2], b"12")
        self.assertNotIn(b"My SDS", upstream.content)
        self.assertNotIn("Cookie", upstream.headers)

    def test_pdf_over_the_json_cap_is_accepted(self):
        content = b"%PDF-1.4\n" + b"x" * (
            settings.INV_MGR_MAX_JSON_BODY_BYTES * 3
        )
        stub = self.stub_upstream(httpx.Response(202, json=_status()))

        response = self.by_pdf(files={"file": ("a.pdf", content, "x/y")})

        self.assertEqual(response.status_code, 202)
        self.assertEqual(_parts(stub.requests[0])["file"][0][2], content)

    def test_refusals_without_an_upstream_call(self):
        pdf = ("a.pdf", PDF, "application/pdf")
        for files, data, details in (
            (
                {"file": ("a.pdf", b"<html>%PDF-</html>", "application/pdf")},
                {"locationId": "12"},
                {"field": "file", "reason": "not_a_pdf"},
            ),
            ([("file", pdf), ("file", pdf)], {"locationId": "12"}, None),
            ({"file": pdf}, {"locationId": "12", "replace": "1"}, None),
            (
                {"file": pdf, "extra": ("b.pdf", PDF, "application/pdf")},
                {"locationId": "12"},
                {"field": "extra"},
            ),
            ({"file": pdf}, {"location_id": "12"}, {"field": "location_id"}),
            ({"file": pdf}, {}, {"field": "locationId"}),
            ({"file": pdf}, {"locationId": "12a"}, {"field": "locationId"}),
            ({"file": pdf}, {"locationId": "-1"}, {"field": "locationId"}),
            ({"file": pdf}, {"locationId": ""}, {"field": "locationId"}),
            (
                {"file": pdf},
                {"locationId": "12345678901"},
                {"field": "locationId"},
            ),
            (
                {"file": pdf},
                {"locationId": ["12", "13"]},
                {"field": "locationId"},
            ),
            (
                {"file": pdf, "locationId": ("l.txt", b"12", "text/plain")},
                {},
                {"field": "locationId"},
            ),
        ):
            if details is None:
                details = {
                    "field": "file" if isinstance(files, list) else "replace"
                }
            with self.subTest(files=files, data=data):
                stub = self.stub_upstream()

                response = self.by_pdf(files=files, data=data)

                self.assert_invalid(response, stub, details)

    def test_file_sent_as_text_is_refused(self):
        stub = self.stub_upstream()

        response = self.by_pdf(
            files={"x": ("a.pdf", PDF, "application/pdf")},
            data={"file": "%PDF-1.7", "locationId": "12"},
        )

        # The unknown part comes first, as sdsadmin checks.
        self.assert_invalid(response, stub, {"field": "x"})

        response = self.call(
            "POST",
            "products/by-pdf",
            data={"file": "%PDF-1.7", "locationId": "12"},
            files={"dummy": ("", b"", "text/plain")},
        )
        self.assert_invalid(response, stub, {"field": "dummy"})

    def test_missing_file_part(self):
        boundary = "b0undary"
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="locationId"'
            f"\r\n\r\n12\r\n--{boundary}--\r\n"
        ).encode()
        stub = self.stub_upstream()

        response = self.call(
            "POST",
            "products/by-pdf",
            content=body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}"
            },
        )

        self.assert_invalid(response, stub, {"field": "file"})

    def test_text_only_file_part(self):
        boundary = "b0undary"
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"'
            f"\r\n\r\n%PDF-1.7\r\n"
            f'--{boundary}\r\nContent-Disposition: form-data; name="locationId"'
            f"\r\n\r\n12\r\n--{boundary}--\r\n"
        ).encode()
        stub = self.stub_upstream()

        response = self.call(
            "POST",
            "products/by-pdf",
            content=body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}"
            },
        )

        self.assert_invalid(response, stub, {"field": "file"})

    def test_wrong_content_type_or_broken_multipart(self):
        for kwargs in (
            {"json": {"file": "%PDF-", "locationId": 12}},
            {"content": PDF, "headers": {"Content-Type": "application/pdf"}},
            {"content": b"", "headers": {}},
            {
                "content": PDF,
                "headers": {"Content-Type": "multipart/form-data"},
            },
            {
                "content": b"garbage without a boundary",
                "headers": {
                    "Content-Type": "multipart/form-data; boundary=zzz"
                },
            },
        ):
            with self.subTest(kwargs=kwargs):
                stub = self.stub_upstream()

                response = self.call("POST", "products/by-pdf", **kwargs)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["message"], "INVALID_REQUEST")
                self.assertIn(response.json()["details"]["field"], ("body",))
                self.assertEqual(stub.requests, [])

    def test_too_many_parts_is_body(self):
        stub = self.stub_upstream()
        files = [("file", ("a.pdf", PDF, "application/pdf"))] * 5

        response = self.by_pdf(files=files)

        self.assert_invalid(response, stub, {"field": "body"})


def _multipart(content, location="12", boundary="b0undary"):
    return (
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="a.pdf"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode()
        + content
        + (
            f"\r\n--{boundary}\r\n"
            'Content-Disposition: form-data; name="locationId"\r\n\r\n'
            f"{location}\r\n--{boundary}--\r\n"
        ).encode()
    )


class PdfSizeCapTest(UploadRouteTestCase):
    CAP = 4096
    TYPE = {"Content-Type": "multipart/form-data; boundary=b0undary"}

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(
            settings, "INV_MGR_MAX_PDF_BYTES", self.CAP
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def post_raw(self, content, headers=None):
        return self.call(
            "POST",
            "products/by-pdf",
            content=content,
            headers={**self.TYPE, **(headers or {})},
        )

    def test_at_the_cap_is_sent(self):
        stub = self.stub_upstream(httpx.Response(202, json=_status()))
        content = b"%PDF-" + b"x" * (self.CAP - 5)

        response = self.post_raw(_multipart(content))

        self.assertEqual(response.status_code, 202)
        self.assertEqual(_parts(stub.requests[0])["file"][0][2], content)

    def test_file_over_the_cap(self):
        stub = self.stub_upstream()
        content = b"%PDF-" + b"x" * self.CAP

        response = self.post_raw(_multipart(content))

        self.assert_invalid(
            response, stub, {"field": "file", "reason": "too_large"}
        )

    def test_over_the_cap_by_content_length(self):
        stub = self.stub_upstream()
        declared = self.CAP + settings.INV_MGR_MAX_JSON_BODY_BYTES + 1

        with mock.patch("app.api.inv_mgr_multipart._capped_stream") as stream:
            response = self.post_raw(
                _multipart(b"%PDF-1.7"),
                headers={"Content-Length": str(declared)},
            )

        self.assert_invalid(
            response, stub, {"field": "file", "reason": "too_large"}
        )
        # Refused on the header alone: the body was never read.
        stream.assert_not_called()

    def test_over_the_cap_without_content_length(self):
        stub = self.stub_upstream()
        content = b"%PDF-" + b"x" * (
            self.CAP + settings.INV_MGR_MAX_JSON_BODY_BYTES
        )
        body = _multipart(content)

        def chunks():
            for start in range(0, len(body), 1000):
                yield body[start : start + 1000]

        response = self.post_raw(chunks())

        self.assert_invalid(
            response, stub, {"field": "file", "reason": "too_large"}
        )

    def test_stream_stops_reading_once_over(self):
        limit = 10

        class Request:
            async def stream(self):
                for _ in range(100):
                    pulled.append(1)
                    yield b"x" * 4

        pulled = []

        async def drain():
            from app.api import inv_mgr_multipart

            async for _ in inv_mgr_multipart._capped_stream(Request(), limit):
                pass

        from app.api.inv_mgr_multipart import _BodyTooLarge

        with self.assertRaises(_BodyTooLarge):
            anyio.run(drain)
        self.assertEqual(len(pulled), 3)

    def test_bad_content_length_is_body(self):
        stub = self.stub_upstream()

        # httpx refuses a malformed header, so the parser is fed directly.
        from app.api.inv_mgr_multipart import _declared_too_large
        from app.exceptions.inv_mgr import InvMgrAPIError

        request = mock.Mock(headers={"content-length": "12x"})
        with self.assertRaises(InvMgrAPIError) as raised:
            _declared_too_large(request)
        self.assertEqual(raised.exception.details, {"field": "body"})
        self.assertEqual(stub.requests, [])

    def test_pdf_cap_does_not_reach_json_routes(self):
        # The JSON routes keep INV_MGR_MAX_JSON_BODY_BYTES, whatever the
        # PDF cap is.
        stub = self.stub_upstream()
        with mock.patch.object(
            settings, "INV_MGR_MAX_PDF_BYTES", 10 * 1024 * 1024
        ):
            response = self.call(
                "POST",
                "products/by-sds-id",
                json={
                    "sdsId": "x" * settings.INV_MGR_MAX_JSON_BODY_BYTES,
                    "locationId": 12,
                },
            )

        self.assert_invalid(response, stub, {"field": "body"})


class UploadStatusRouteTest(UploadRouteTestCase):
    def get_status(self, upload_id=UPLOAD_ID, **kwargs):
        return self.call("GET", f"products/uploads/{upload_id}", **kwargs)

    def test_upstream_call_and_processing(self):
        stub = self.stub_upstream(
            httpx.Response(200, json=_status(progress=42))
        )

        response = self.get_status()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {**PROCESSING_PUBLIC, "progress": 42}
        )
        (upstream,) = stub.requests
        self.assert_upstream(upstream, "GET", f"products/uploads/{UPLOAD_ID}/")
        self.assertEqual(upstream.content, b"")

    def test_upper_case_id_goes_upstream_canonical(self):
        stub = self.stub_upstream(httpx.Response(200, json=_status()))

        self.get_status(UPLOAD_ID.upper())

        self.assertEqual(
            stub.requests[0].url.path,
            library.UPSTREAM_PATH + f"products/uploads/{UPLOAD_ID}/",
        )

    def test_succeeded_with_product_has_opaque_sds_ids(self):
        for already in (False, True):
            with self.subTest(already=already):
                self.stub_upstream(
                    httpx.Response(
                        200,
                        json=_status(
                            status="succeeded",
                            progress=100,
                            product=PRODUCT_UPSTREAM,
                            already_in_location=already,
                        ),
                    )
                )

                response = self.get_status()

                answer = response.json()
                self.assertEqual(answer["status"], "succeeded")
                self.assertEqual(answer["alreadyInLocation"], already)
                product = answer["product"]
                self.assertEqual(_sds_id(product.pop("sdsId")), 285382)
                self.assertEqual(_sds_id(product.pop("newerSdsId")), 391204)
                self.assertEqual(product, writes.PRODUCT_PUBLIC)
                self.assert_no_leak(response)

    def test_succeeded_pending_approval(self):
        self.stub_upstream(
            httpx.Response(
                200,
                json=_status(
                    status="succeeded", progress=100, pending_approval=True
                ),
            )
        )

        answer = self.get_status().json()

        self.assertTrue(answer["pendingApproval"])
        self.assertIsNone(answer["product"])

    def test_every_failed_reason(self):
        for reason in FAILED_REASONS:
            resets_at = (
                "2026-12-30T08:00:00Z" if reason == "quota_exceeded" else None
            )
            with self.subTest(reason=reason):
                self.stub_upstream(
                    httpx.Response(
                        200,
                        json=_status(
                            status="failed",
                            progress=100,
                            reason=reason,
                            resets_at=resets_at,
                        ),
                    )
                )

                answer = self.get_status().json()

                self.assertEqual(answer["status"], "failed")
                self.assertEqual(answer["reason"], reason)
                self.assertEqual(answer["resetsAt"], resets_at)

    def test_unknown_reason_is_extraction_failed(self):
        self.stub_upstream(
            httpx.Response(
                200,
                json=_status(status="failed", progress=100, reason="nas_down"),
            )
        )

        answer = self.get_status().json()

        self.assertEqual(answer["reason"], "extraction_failed")

    def test_unknown_status_or_extra_fields(self):
        self.stub_upstream(httpx.Response(200, json=_status(status="queued")))
        response = self.get_status()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["message"], "UNAVAILABLE")

        # Fields sdsadmin may add are dropped.
        self.stub_upstream(
            httpx.Response(
                200, json=_status(file_path="/nas/x.pdf", email="a@b.c")
            )
        )
        response = self.get_status()
        self.assertEqual(response.json(), PROCESSING_PUBLIC)

    def test_bad_upload_id_is_404_without_upstream(self):
        for upload_id in (
            "not-a-uuid",
            "1234",
            UPLOAD_ID.replace("-", ""),
            "{" + UPLOAD_ID + "}",
            "urn:uuid:" + UPLOAD_ID,
            UPLOAD_ID + "0",
            UPLOAD_ID[:-1] + "g",
            "%2e%2e",
        ):
            with self.subTest(upload_id=upload_id):
                stub = self.stub_upstream()

                response = self.get_status(upload_id)

                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json()["message"], "ID_NOT_FOUND")
                self.assertEqual(stub.requests, [])

    def test_key_is_checked_before_the_id(self):
        stub = self.stub_upstream()

        response = self.get_status("nope", headers={"X-INV-MGR-API-KEY": ""})

        self.assertEqual(response.status_code, 401)
        self.assertEqual(stub.requests, [])

    def test_upstream_404_names_the_id_as_sent(self):
        sent = UPLOAD_ID.upper()
        self.stub_upstream(
            httpx.Response(
                404, json=_envelope("INV_MGR_API_NOT_FOUND", ids=[UPLOAD_ID])
            )
        )

        response = self.get_status(sent)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {"message": "ID_NOT_FOUND", "details": {"ids": [sent]}},
        )


# (upstream status, upstream body, public status, message, details)
SHARED_ERROR_ROWS = (
    (
        404,
        _envelope("INV_MGR_API_NOT_FOUND", ids=[12]),
        404,
        "ID_NOT_FOUND",
        {"ids": [12]},
    ),
    (403, _envelope("DEFAULT_NOT_PERMISSION"), 403, "FORBIDDEN", {}),
    (
        400,
        _envelope("INVENTORY_LOCATION_ADMIN_ROLE_BAD_REQUEST"),
        403,
        "FORBIDDEN",
        {},
    ),
    (
        403,
        _envelope(
            "INV_MGR_API_SCOPE_REQUIRED", required_scope="product:write"
        ),
        403,
        "SCOPE_REQUIRED",
        {"requiredScope": "product:write"},
    ),
    (
        400,
        _envelope("SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS"),
        409,
        "PLAN_LIMIT_REACHED",
        {},
    ),
    (
        400,
        _envelope("INVENTORY_LOCATION_BINDER_SDS_PACKAGE_LIMIT"),
        409,
        "PLAN_LIMIT_REACHED",
        {},
    ),
    (
        403,
        _envelope("MCP_ADD_SDS_LIMIT_EXCEEDED", resets_at="2026-12-30T08:00Z"),
        409,
        "QUOTA_EXCEEDED",
        {"resetsAt": "2026-12-30T08:00Z"},
    ),
    (
        403,
        _envelope("MCP_ADD_SDS_LIMIT_EXCEEDED", resets_at=None),
        409,
        "QUOTA_EXCEEDED",
        {"resetsAt": None},
    ),
    (
        400,
        _envelope("INV_MGR_API_INVALID_REQUEST", field="location_id"),
        400,
        "INVALID_REQUEST",
        {"field": "locationId"},
    ),
)


class UploadErrorRowsTest(UploadRouteTestCase):
    def adds(self):
        return (
            (
                "by-url",
                lambda: self.by_url(
                    {"url": "https://x.example/a.pdf", "locationId": 12}
                ),
            ),
            ("by-pdf", self.by_pdf),
        )

    def test_shared_rows_on_both_adds(self):
        for name, add in self.adds():
            for up_status, body, code, message, details in SHARED_ERROR_ROWS:
                with self.subTest(route=name, error=body["error_code"]):
                    self.stub_upstream(httpx.Response(up_status, json=body))

                    response = add()

                    self.assertEqual(response.status_code, code)
                    self.assertEqual(
                        response.json(),
                        {"message": message, "details": details},
                    )
                    self.assert_no_leak(response)

    def test_file_and_url_reasons_pass_through(self):
        for name, add in self.adds():
            field = "url" if name == "by-url" else "file"
            reasons = ["not_a_pdf", "too_large", "too_many_pages"]
            if name == "by-url":
                reasons += ["url_not_allowed", "fetch_failed"]
            for reason in reasons:
                with self.subTest(route=name, reason=reason):
                    self.stub_upstream(
                        httpx.Response(
                            400,
                            json=_envelope(
                                "INV_MGR_API_INVALID_REQUEST",
                                field=field,
                                reason=reason,
                            ),
                        )
                    )

                    response = add()

                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        response.json(),
                        {
                            "message": "INVALID_REQUEST",
                            "details": {"field": field, "reason": reason},
                        },
                    )
                    self.assert_no_leak(response)

    def test_busy_and_rate_limit_carry_retry_after(self):
        for name, add in self.adds():
            for body, up_status, code, message in (
                (_envelope("MCP_ADD_SDS_BUSY"), 503, 503, "UNAVAILABLE"),
                (
                    _envelope("INV_MGR_API_RATE_LIMITED", limit="heavy"),
                    429,
                    429,
                    "RATE_LIMITED",
                ),
            ):
                with self.subTest(route=name, error=body["error_code"]):
                    self.stub_upstream(
                        httpx.Response(
                            up_status, json=body, headers={"Retry-After": "2"}
                        )
                    )

                    response = add()

                    self.assertEqual(response.status_code, code)
                    self.assertEqual(response.json()["message"], message)
                    self.assertEqual(response.headers["Retry-After"], "2")

    def test_upstream_fetch_timeout_is_504(self):
        self.stub_upstream(
            httpx.Response(
                504, json=_envelope("INV_MGR_API_URL_FETCH_TIMEOUT")
            )
        )

        response = self.by_url({"url": "https://x.example/a", "locationId": 1})

        self.assertEqual(response.status_code, 504)
        self.assertEqual(
            response.json(), {"message": "UPSTREAM_TIMEOUT", "details": {}}
        )
        self.assert_no_leak(response)

    def test_gateway_timeout_on_by_url_is_the_same_504(self):
        self.stub_upstream(httpx.ReadTimeout("slow"))

        response = self.by_url({"url": "https://x.example/a", "locationId": 1})

        self.assertEqual(response.status_code, 504)
        self.assertEqual(
            response.json(), {"message": "UPSTREAM_TIMEOUT", "details": {}}
        )

    def test_gateway_timeout_on_the_status_read_stays_503(self):
        self.stub_upstream(httpx.ReadTimeout("slow"))

        response = self.call("GET", f"products/uploads/{UPLOAD_ID}")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["message"], "UNAVAILABLE")

    def test_gateway_timeout_on_by_pdf_is_outcome_unknown(self):
        # The file was sent: a second upload would start a second job.
        self.stub_upstream(httpx.ReadTimeout("slow"))

        response = self.by_pdf()

        self.assertEqual(response.status_code, 504)
        self.assertEqual(
            response.json(), {"message": "UPSTREAM_TIMEOUT", "details": {}}
        )

    def test_non_json_2xx_and_redirect_are_503(self):
        for answer in (
            httpx.Response(202, content=b"accepted"),
            httpx.Response(302, headers={"Location": "http://evil.test/"}),
        ):
            with self.subTest(status=answer.status_code):
                self.stub_upstream(answer)

                response = self.by_pdf()

                self.assertEqual(response.status_code, 503)
                self.assertNotIn("evil", response.text)


class UploadFailedKeyGuardTest(UploadRouteTestCase):
    ip = "198.51.100.91"

    def test_missing_key_is_refused_before_the_body_is_read(self):
        received = []

        async def receive():
            received.append(1)
            return {"type": "http.request", "body": PDF, "more_body": False}

        sent = []

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/inv-mgr/v1/products/by-pdf",
            "raw_path": b"/inv-mgr/v1/products/by-pdf",
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"testserver"),
                (b"x-real-ip", self.ip.encode()),
                (b"content-type", b"multipart/form-data; boundary=x"),
                (b"content-length", str(25 * 1024 * 1024).encode()),
            ],
            "client": ("127.0.0.1", 1),
            "server": ("testserver", 80),
        }

        anyio.run(app, scope, receive, send)

        self.assertEqual(sent[0]["status"], 401)
        self.assertEqual(received, [])

    def test_bad_key_is_counted_and_stopped_before_upstream(self):
        limit = int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])
        stub = self.stub_upstream(
            *[
                httpx.Response(401, json=_envelope("INV_MGR_API_KEY_INVALID"))
                for _ in range(limit)
            ]
        )
        headers = {"X-INV-MGR-API-KEY": "not-a-real-key"}

        for _ in range(limit):
            response = self.by_pdf(headers=headers)
            self.assertEqual(response.status_code, 401)
        with mock.patch("app.api.inv_mgr.read_pdf_upload") as read:
            response = self.by_pdf(headers=headers)

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["message"], "RATE_LIMITED")
        self.assertIn("Retry-After", response.headers)
        self.assertEqual(len(stub.requests), limit)
        read.assert_not_called()

    def test_gateway_timeout_does_not_prove_the_key(self):
        from app.throttling import _UNPROVEN

        self.assertIn("UPSTREAM_TIMEOUT", _UNPROVEN)


UPLOAD_OPERATIONS = {
    ("/inv-mgr/v1/products/by-url", "post"): (
        "202",
        {"400", "401", "403", "404", "409", "429", "503", "504"},
    ),
    ("/inv-mgr/v1/products/by-pdf", "post"): (
        "202",
        {"400", "401", "403", "404", "409", "429", "503", "504"},
    ),
    ("/inv-mgr/v1/products/uploads/{uploadId}", "get"): (
        "200",
        {"400", "401", "403", "404", "429", "503"},
    ),
}


class UploadOpenAPITest(UploadRouteTestCase):
    def schema(self):
        return self.client.get("/openapi.json").json()

    def test_operations_document_status_errors_and_examples(self):
        paths = self.schema()["paths"]

        for (path, method), (success, errors) in UPLOAD_OPERATIONS.items():
            with self.subTest(path=path):
                operation = paths[path][method]
                self.assertEqual(
                    set(operation["responses"]), errors | {success}
                )
                self.assertIn("product:write", operation["description"])
                content = operation["responses"][success]["content"]
                example = content["application/json"]["example"]
                self.assertEqual(set(example), set(PROCESSING_PUBLIC))
                # Null fields kept.
                self.assertIn("resetsAt", example)
                ref = content["application/json"]["schema"]["$ref"]
                self.assertTrue(ref.endswith("/UploadStatusSchema"))

    def test_status_schema_lists_every_value(self):
        components = self.schema()["components"]["schemas"]

        self.assertEqual(
            components["UploadState"]["enum"],
            ["processing", "succeeded", "failed"],
        )
        self.assertEqual(
            components["UploadFailureReason"]["enum"], list(FAILED_REASONS)
        )
        status = components["UploadStatusSchema"]
        self.assertEqual(set(status["properties"]), set(PROCESSING_PUBLIC))
        self.assertEqual(status["properties"]["uploadId"]["format"], "uuid")

    def test_request_bodies(self):
        paths = self.schema()["paths"]

        url = paths["/inv-mgr/v1/products/by-url"]["post"]["requestBody"]
        url = url["content"]["application/json"]
        self.assertEqual(
            set(url["schema"]["properties"]), {"url", "locationId"}
        )
        self.assertEqual(url["schema"]["properties"]["url"]["maxLength"], 2048)
        self.assertIs(url["schema"]["additionalProperties"], False)
        self.assertIn("example", url)

        pdf = paths["/inv-mgr/v1/products/by-pdf"]["post"]["requestBody"]
        self.assertEqual(set(pdf["content"]), {"multipart/form-data"})
        form = pdf["content"]["multipart/form-data"]["schema"]
        self.assertEqual(form["properties"]["file"]["format"], "binary")
        self.assertEqual(form["properties"]["locationId"]["type"], "integer")
        self.assertEqual(set(form["required"]), {"file", "locationId"})

        status = paths["/inv-mgr/v1/products/uploads/{uploadId}"]["get"]
        (param,) = status["parameters"]
        self.assertEqual(param["name"], "uploadId")
        self.assertNotIn("requestBody", status)

    def test_descriptions_state_the_contract(self):
        paths = self.schema()["paths"]

        for path in ("by-url", "by-pdf"):
            with self.subTest(path=path):
                text = paths[f"/inv-mgr/v1/products/{path}"]["post"][
                    "description"
                ]
                for phrase in (
                    "202",
                    "GET /products/uploads/{uploadId}",
                    "one hour",
                    "30-day add quota",
                    "MCP API",
                    "does not count",
                    "new upload",
                    "alreadyInLocation",
                    "not counted again",
                    "25 MB",
                    "200 pages",
                    "permission to add SDSs",
                    "heavy route",
                ):
                    self.assertIn(phrase, text)
        url = paths["/inv-mgr/v1/products/by-url"]["post"]
        self.assertIn("UPSTREAM_TIMEOUT", url["description"])
        self.assertIn(
            "UPSTREAM_TIMEOUT", url["responses"]["504"]["description"]
        )
        for code in ("400", "409"):
            self.assertIn("details", url["responses"][code]["description"])
        self.assertIn("resetsAt", url["responses"]["409"]["description"])


class JsonAndSchemaTest(UploadRouteTestCase):
    def test_status_body_is_json_with_camel_case_only(self):
        self.stub_upstream(httpx.Response(202, json=_status()))

        response = self.by_pdf()

        body = json.loads(response.content)
        self.assertNotIn("upload_id", body)
        self.assertEqual(body["uploadId"], UPLOAD_ID)


# -- second review (2026-12-12) -------------------------------------------

BOUNDARY = "b0undary"
TYPE = f"multipart/form-data; boundary={BOUNDARY}"
# Generous: the hostile inputs below took seconds to minutes in
# python-multipart 0.0.6; the strict reader answers in milliseconds.
FAST = 1.0


def _part(name, content, filename=None, extra=b""):
    disposition = f'form-data; name="{name}"'
    if filename is not None:
        disposition += f'; filename="{filename}"'
    return (
        f"Content-Disposition: {disposition}\r\n".encode()
        + extra
        + b"\r\n"
        + content
    )


def _body(*parts, boundary=BOUNDARY, preamble=b"", end=b"\r\n"):
    dash = b"--" + boundary.encode()
    out = preamble + (b"\r\n" if preamble else b"")
    for part in parts:
        out += dash + b"\r\n" + part + b"\r\n"
    return out + dash + b"--" + end


def _good_parts(pdf=PDF, location=b"12"):
    return (
        _part("file", pdf, filename="a.pdf"),
        _part("locationId", location),
    )


def _no_framework_parser():
    """Fails the test if python-multipart or Starlette's parser runs."""
    boom = AssertionError("framework multipart parser used")
    return (
        mock.patch(
            "starlette.formparsers.MultiPartParser.parse", side_effect=boom
        ),
        mock.patch(
            "multipart.multipart.parse_options_header", side_effect=boom
        ),
        mock.patch(
            "multipart.multipart.MultipartParser.write", side_effect=boom
        ),
    )


class StrictMultipartTest(UploadRouteTestCase):
    """Second review, H1: python-multipart 0.0.6 (CVE-2024-24762,
    CVE-2024-53981) never sees a by-pdf body."""

    def post_raw(self, content, content_type=TYPE):
        patches = _no_framework_parser()
        with patches[0], patches[1], patches[2]:
            started = time.monotonic()
            response = self.call(
                "POST",
                "products/by-pdf",
                content=content,
                headers={"Content-Type": content_type},
            )
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, FAST)
        return response

    def assert_sent(self, response, stub, pdf=PDF):
        self.assertEqual(response.status_code, 202, response.text)
        parts = _parts(stub.requests[0])
        self.assertEqual(parts["file"], [("SDS.pdf", "application/pdf", pdf)])
        self.assertEqual(parts["location_id"][0][2], b"12")

    def test_hostile_content_type_is_400_without_parsing(self):
        for content_type in (
            # The reviewer's ReDoS header (exponential in 0.0.6).
            'multipart/form-data; !="' + "\\" * 30,
            "multipart/form-data; boundary=x; " + 'a="' + "\\" * 5000,
            TYPE + " " * 5000,
            "multipart/form-data; boundary=" + "a" * 10_000,
        ):
            with self.subTest(content_type=content_type[:40]):
                stub = self.stub_upstream()

                response = self.post_raw(
                    _body(*_good_parts()), content_type=content_type
                )

                self.assert_invalid(response, stub, {"field": "body"})

    def test_content_type_pattern_is_linear(self):
        from app.api.inv_mgr_multipart import CONTENT_TYPE

        for hostile in (
            'multipart/form-data; boundary="' + "a " * 50_000,
            "multipart/form-data;" + " " * 100_000 + "x",
            "multipart/form-data; boundary=" + "a" * 100_000,
        ):
            started = time.monotonic()
            self.assertIsNone(CONTENT_TYPE.fullmatch(hostile))
            self.assertLess(time.monotonic() - started, FAST)

    def test_strict_content_type(self):
        for content_type in (
            TYPE + "; charset=utf-8",
            "multipart/form-data; charset=utf-8; boundary=b0undary",
            "multipart/form-data; boundary=",
            'multipart/form-data; boundary=""',
            "multipart/form-data; boundary=" + "a" * 71,
            "multipart/form-data; boundary=a b",
            'multipart/form-data; boundary="ab "',
            "multipart/form-data; boundary=a\\b",
            "multipart/mixed; boundary=b0undary",
            "multipart/form-data; boundary=b0undary; boundary=x",
        ):
            with self.subTest(content_type=content_type):
                stub = self.stub_upstream()

                response = self.post_raw(
                    _body(*_good_parts()), content_type=content_type
                )

                self.assert_invalid(response, stub, {"field": "body"})

    def test_hostile_part_content_disposition_is_400(self):
        for disposition in (
            # The reviewer's ReDoS part header (exponential in 0.0.6).
            b'form-data; !="' + b"\\" * 30,
            b'form-data; name="file"; !="' + b"\\" * 5000,
            b'form-data; name="file' + b"\\" * 5000,
        ):
            with self.subTest(disposition=disposition[:30]):
                stub = self.stub_upstream()
                part = b"Content-Disposition: " + disposition + b"\r\n\r\nx"

                response = self.post_raw(_body(part, *_good_parts()))

                self.assert_invalid(response, stub, {"field": "body"})

    def test_trailing_junk_is_400_and_never_logged(self):
        stub = self.stub_upstream()
        junk = b"JUNK-FROM-THE-CLIENT" * 10_000

        records = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = records.append
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            with self.assertNoLogs("app", "DEBUG"), self.assertNoLogs(
                "multipart", "DEBUG"
            ):
                response = self.post_raw(
                    _body(*_good_parts(), end=b"\r\n" + junk)
                )
        finally:
            root.removeHandler(handler)

        self.assert_invalid(response, stub, {"field": "body"})
        self.assertNotIn("JUNK", response.text)
        for record in records:
            self.assertNotIn("JUNK", record.getMessage())

    def test_closing_boundary_with_or_without_crlf(self):
        for end in (b"\r\n", b""):
            with self.subTest(end=end):
                stub = self.stub_upstream(httpx.Response(202, json=_status()))

                response = self.post_raw(_body(*_good_parts(), end=end))

                self.assert_sent(response, stub)

    def test_odd_but_legal_bodies(self):
        quoted = "a'()+_,-./:=? z"
        tricky_pdf = (
            b"%PDF-1.7\n"
            b"not at a line start --b0undary\r\n"
            b"\r\n--b0undaryX is a longer line\r\n"
            b"\r\n--b0undar\r\n"
            b"%%EOF"
        )
        for name, content, content_type, pdf in (
            (
                "quoted boundary",
                _body(*_good_parts(), boundary=quoted),
                f'multipart/form-data; boundary="{quoted}"',
                PDF,
            ),
            (
                "case and spaces",
                _body(*_good_parts()),
                "Multipart/Form-Data ;  BOUNDARY=b0undary ",
                PDF,
            ),
            (
                "preamble",
                _body(*_good_parts(), preamble=b"ignored preamble"),
                TYPE,
                PDF,
            ),
            (
                "extra part headers",
                _body(
                    _part(
                        "file",
                        PDF,
                        filename="x.pdf",
                        extra=b"Content-Type: application/pdf\r\n"
                        b"X-Other: 1\r\n",
                    ),
                    _part("locationId", b"12", extra=b"content-type: t\r\n"),
                ),
                TYPE,
                PDF,
            ),
            (
                "boundary-like text in the PDF",
                _body(*_good_parts(pdf=tricky_pdf)),
                TYPE,
                tricky_pdf,
            ),
            (
                "padding after a delimiter",
                _body(*_good_parts()).replace(
                    b"--b0undary\r\n", b"--b0undary \t\r\n"
                ),
                TYPE,
                PDF,
            ),
            (
                # byte for byte what System.Net.Http's
                # MultipartFormDataContent writes (DIMA-11408 QA)
                ".NET client",
                _body(
                    b"Content-Type: application/pdf\r\n"
                    b"Content-Disposition: form-data; name=file; "
                    b"filename=a.pdf; filename*=utf-8''a.pdf\r\n\r\n" + PDF,
                    b"Content-Type: text/plain; charset=utf-8\r\n"
                    b"Content-Disposition: form-data; name=locationId"
                    b"\r\n\r\n12",
                ),
                f'multipart/form-data; boundary="{BOUNDARY}"',
                PDF,
            ),
            (
                ".NET client, file name with an accent",
                _body(
                    b"Content-Disposition: form-data; name=file; "
                    b'filename="=?utf-8?B?w6kucGRm?="; '
                    b"filename*=utf-8''%C3%A9.pdf\r\n\r\n" + PDF,
                    _part("locationId", b"12"),
                ),
                TYPE,
                PDF,
            ),
            (
                "filename* only",
                _body(
                    b'Content-Disposition: form-data; name="file"; '
                    b"filename*=UTF-8''a.pdf\r\n\r\n" + PDF,
                    _part("locationId", b"12"),
                ),
                TYPE,
                PDF,
            ),
            (
                "escaped quote in a file name",
                _body(
                    b'Content-Disposition: form-data; filename="a\\"b.pdf";'
                    b" name=file\r\n\r\n" + PDF,
                    _part("locationId", b"12"),
                ),
                TYPE,
                PDF,
            ),
        ):
            with self.subTest(name=name):
                stub = self.stub_upstream(httpx.Response(202, json=_status()))

                response = self.post_raw(content, content_type)

                self.assert_sent(response, stub, pdf=pdf)

    def test_malformed_parts_are_body(self):
        location = _part("locationId", b"12")
        pdf_head = b'Content-Disposition: form-data; name="file"'
        for name, content in (
            ("no closing boundary", _body(*_good_parts())[:-14]),
            ("no boundary at all", b"just bytes"),
            (
                "repeated filename*",
                _body(
                    pdf_head
                    + b"; filename*=UTF-8''a.pdf; filename*=UTF-8''b.pdf"
                    + b"\r\n\r\n"
                    + PDF,
                    location,
                ),
            ),
            (
                "filename* without a value",
                _body(pdf_head + b"; filename*=\r\n\r\n" + PDF, location),
            ),
            (
                "unknown parameter",
                _body(
                    pdf_head + b'; filename="a.pdf"; size=1\r\n\r\n' + PDF,
                    location,
                ),
            ),
            (
                "continuation line",
                _body(
                    pdf_head + b';\r\n filename="a"\r\n\r\n' + PDF, location
                ),
            ),
            (
                "no Content-Disposition",
                _body(
                    b"Content-Type: application/pdf\r\n\r\n" + PDF, location
                ),
            ),
            (
                "two Content-Disposition",
                _body(
                    pdf_head + b'; filename="a"\r\n' + pdf_head + b"\r\n\r\n",
                    location,
                ),
            ),
            (
                "not form-data",
                _body(
                    b'Content-Disposition: attachment; name="file"; '
                    b'filename="a"\r\n\r\n' + PDF,
                    location,
                ),
            ),
            ("no name", _body(b"Content-Disposition: form-data\r\n\r\nx")),
            (
                "repeated name",
                _body(
                    b'Content-Disposition: form-data; name="a"; name="b"'
                    b"\r\n\r\nx"
                ),
            ),
            (
                "unclosed quote",
                _body(b'Content-Disposition: form-data; name="file\r\n\r\nx'),
            ),
            ("no headers", _body(b"\r\n" + PDF, location)),
            (
                "header block over 16 KiB",
                _body(
                    pdf_head
                    + b'; filename="a"\r\nX-Pad: '
                    + b"p" * (16 * 1024)
                    + b"\r\n\r\n"
                    + PDF,
                    location,
                ),
            ),
            (
                "LF line endings",
                _body(*_good_parts()).replace(b"\r\n", b"\n"),
            ),
        ):
            with self.subTest(name=name):
                stub = self.stub_upstream()

                response = self.post_raw(content)

                self.assert_invalid(response, stub, {"field": "body"})

    def test_text_parts_are_tiny(self):
        for parts, field in (
            (_good_parts(location=b"1" * 11), "locationId"),
            (_good_parts(location=b"1" * 1_000_000), "locationId"),
            (
                (*_good_parts(), _part("comment", b"c" * 1_000_000)),
                "comment",
            ),
        ):
            with self.subTest(field=field, size=len(parts[-1])):
                stub = self.stub_upstream()

                response = self.post_raw(_body(*parts))

                self.assert_invalid(response, stub, {"field": field})


class FrameworkMultipartLoggingTest(UploadRouteTestCase):
    def test_multipart_loggers_are_quiet(self):
        # Defence in depth for /sds/upload/ (CVE-2024-53981): its
        # per-byte warnings are dropped. A logging level only.
        for name in ("multipart", "multipart.multipart", "python_multipart"):
            with self.subTest(logger=name):
                self.assertEqual(
                    logging.getLogger(name).getEffectiveLevel(), logging.ERROR
                )


class UnprovenKeyByPdfTest(UploadRouteTestCase):
    """Second review, M1: a key the failed-key guard has not seen work is
    proven with one `GET me/` before the body is read."""

    ip = "198.51.100.93"
    KEY = {"X-INV-MGR-API-KEY": "made-up-key"}

    def by_pdf_tracking_reads(self, **kwargs):
        from app.api import inv_mgr_multipart

        real = inv_mgr_multipart._capped_stream
        with mock.patch.object(
            inv_mgr_multipart, "_capped_stream", side_effect=real
        ) as stream:
            response = self.by_pdf(headers=self.KEY, **kwargs)
        return response, stream.called

    def test_made_up_key_is_counted_and_its_body_never_read(self):
        limit = int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])
        stub = self.stub_upstream(
            *[
                httpx.Response(401, json=_envelope("INV_MGR_API_KEY_INVALID"))
                for _ in range(limit)
            ]
        )

        for _ in range(limit):
            response, read = self.by_pdf_tracking_reads()
            self.assertEqual(response.status_code, 401)
            self.assertFalse(read)
        response, read = self.by_pdf_tracking_reads()

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["message"], "RATE_LIMITED")
        self.assertFalse(read)
        self.assertEqual(len(stub.requests), limit)
        for request in stub.requests:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.path, library.UPSTREAM_PATH + "me/")

    def test_refused_body_of_a_made_up_key_is_never_reached(self):
        # A body the gateway would refuse is not read for such a key.
        limit = int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])
        stub = self.stub_upstream(
            *[
                httpx.Response(401, json=_envelope("INV_MGR_API_KEY_INVALID"))
                for _ in range(limit)
            ]
        )
        junk = {"file": ("a.pdf", b"NOTPDF" * 10_000, "application/pdf")}

        codes = [
            self.by_pdf_tracking_reads(files=junk) for _ in range(limit + 3)
        ]

        self.assertEqual(
            [response.status_code for response, _ in codes],
            [401] * limit + [429] * 3,
        )
        self.assertFalse(any(read for _, read in codes))
        self.assertEqual(len(stub.requests), limit)

    def test_working_key_is_proven_once_then_remembered(self):
        stub = self.stub_upstream(
            httpx.Response(200, json=base.ME_UPSTREAM),
            httpx.Response(202, json=_status()),
            httpx.Response(202, json=_status()),
        )

        first, read = self.by_pdf_tracking_reads()
        self.assertEqual(first.status_code, 202)
        self.assertTrue(read)
        second, _ = self.by_pdf_tracking_reads()

        self.assertEqual(second.status_code, 202)
        self.assertEqual(
            [(r.method, r.url.path) for r in stub.requests],
            [
                ("GET", library.UPSTREAM_PATH + "me/"),
                ("POST", library.UPSTREAM_PATH + "products/by-pdf/"),
                ("POST", library.UPSTREAM_PATH + "products/by-pdf/"),
            ],
        )

    def test_known_good_key_makes_no_extra_call(self):
        stub = self.stub_upstream(httpx.Response(202, json=_status()))

        response = self.by_pdf()

        self.assertEqual(response.status_code, 202)
        (request,) = stub.requests
        self.assertEqual(
            request.url.path, library.UPSTREAM_PATH + "products/by-pdf/"
        )

    def test_upstream_down_during_the_proof_is_503_without_reading(self):
        for failure in (
            httpx.ConnectError("down"),
            httpx.Response(503, json=_envelope("DATABASE_UNAVAILABLE")),
        ):
            with self.subTest(failure=type(failure).__name__):
                stub = self.stub_upstream(failure)

                response, read = self.by_pdf_tracking_reads()

                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["message"], "UNAVAILABLE")
                self.assertFalse(read)
                self.assertEqual(len(stub.requests), 1)

    def test_scope_is_still_upstreams_call(self):
        # `GET me/` passes for any active key; the real call says 403.
        stub = self.stub_upstream(
            httpx.Response(200, json=base.ME_UPSTREAM),
            httpx.Response(
                403,
                json=_envelope(
                    "INV_MGR_API_SCOPE_REQUIRED",
                    required_scope="product:write",
                ),
            ),
        )

        response, _ = self.by_pdf_tracking_reads()

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["message"], "SCOPE_REQUIRED")
        self.assertEqual(len(stub.requests), 2)


class ByPdfUpstreamTooLargeTest(UploadRouteTestCase):
    def test_upstream_413_is_too_large(self):
        # Second review, L5: an edge 413 (no error_code) answers as the
        # gateway's own size refusal.
        for body in (b"<html>413</html>", b""):
            with self.subTest(body=body):
                self.stub_upstream(httpx.Response(413, content=body))

                response = self.by_pdf()

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": "file", "reason": "too_large"},
                    },
                )


class ByUrlTimeoutTest(UploadRouteTestCase):
    """Second review, L4: only the read part of the timeout is the long
    by-url one, and only a read timeout is UPSTREAM_TIMEOUT."""

    def add(self):
        return self.by_url({"url": "https://x.example/a.pdf", "locationId": 1})

    def test_connect_write_and_pool_keep_the_normal_timeout(self):
        stub = self.stub_upstream(httpx.Response(202, json=_status()))

        self.add()

        timeout = stub.requests[0].extensions["timeout"]
        self.assertEqual(
            timeout,
            {
                "connect": settings.SDS_API_TIMEOUT,
                "read": settings.INV_MGR_BY_URL_TIMEOUT,
                "write": settings.SDS_API_TIMEOUT,
                "pool": settings.SDS_API_TIMEOUT,
            },
        )

    def test_only_a_read_timeout_is_upstream_timeout(self):
        for failure, code, message in (
            (httpx.ReadTimeout("slow"), 504, "UPSTREAM_TIMEOUT"),
            (httpx.ConnectTimeout("down"), 503, "UNAVAILABLE"),
            (httpx.PoolTimeout("busy"), 503, "UNAVAILABLE"),
            (httpx.WriteTimeout("stuck"), 503, "UNAVAILABLE"),
            (httpx.ReadError("closed after send"), 504, "UPSTREAM_TIMEOUT"),
            (httpx.ConnectError("refused"), 503, "UNAVAILABLE"),
        ):
            with self.subTest(failure=type(failure).__name__):
                self.stub_upstream(failure)

                response = self.add()

                self.assertEqual(response.status_code, code)
                self.assertEqual(
                    response.json(), {"message": message, "details": {}}
                )
