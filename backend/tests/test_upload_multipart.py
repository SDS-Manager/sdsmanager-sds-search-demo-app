"""POST /sds/upload/ reads its multipart body with python-multipart.

Pins the parser to 0.0.32, the newest release that runs on the
production Python 3.10 (DIMA-11482), checks that files and form fields
still reach the service unchanged, and that UploadGuardMiddleware refuses
unauthorised, non-multipart and oversized bodies before they are parsed.
The service is replaced by a mock, so these tests run offline:
`python -m unittest discover -s tests -t .`
"""

import asyncio
import os
import unittest
from importlib import metadata
from unittest import mock

from cryptography.fernet import Fernet

os.environ.setdefault("SDS_API_URL", "http://upstream.test/api/public")
os.environ.setdefault("SECRET_KEY", Fernet.generate_key().decode())
os.environ.setdefault("CORS_ORIGINS", '["http://localhost:3000"]')
os.environ.setdefault("CORS_ALLOW_CREDENTIALS", "true")
os.environ.setdefault("CORS_ALLOW_METHODS", '["*"]')
os.environ.setdefault("CORS_ALLOW_HEADERS", '["*"]')

from fastapi.testclient import TestClient  # noqa: E402

from starlette.requests import Request  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.main import app  # noqa: E402
from app.schemas.sds import SDSUploadRequestIdSchema  # noqa: E402
from app.services.sds_service import SDSService  # noqa: E402
from app.upload_guard import (  # noqa: E402
    MAX_TEXT_PART_BYTES,
    max_upload_body_bytes,
)

KEY_HEADER = {"X-SDS-SEARCH-ACCESS-API-KEY": "test-customer-key"}
KEY_HEADER_NAME = b"x-sds-search-access-api-key"
# Pinned in requirements.txt. 0.0.35+ also fixes GHSA-qj86-fwff-p8c8
# but needs Python 3.11; see .claude/plans/2026-12-18-DIMA-11482-*.md.
MINIMUM_PARSER_VERSION = (0, 0, 32)
PDF_ONE = b"%PDF-1.4 first file"
PDF_TWO = b"%PDF-1.4 second file \x00\xff\r\n--not-a-boundary"


class ParserVersionTest(unittest.TestCase):
    def test_parser_is_at_least_the_pinned_release(self):
        installed = tuple(
            int(part)
            for part in metadata.version("python-multipart").split(".")[:3]
        )
        self.assertGreaterEqual(installed, MINIMUM_PARSER_VERSION)


class UploadMultipartTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.seen = {}

        async def upload_sds(_service, **kwargs):
            self.seen = dict(kwargs)
            self.seen["files"] = [
                (f.filename, f.content_type, await f.read())
                for f in kwargs["files"]
            ]
            return SDSUploadRequestIdSchema(id="req-1")

        patcher = mock.patch.object(SDSService, "upload_sds", upload_sds)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_files_and_form_fields_reach_the_service(self):
        response = self.client.post(
            "/sds/upload/?fe=true",
            headers=KEY_HEADER,
            files=[
                ("file", ("one.pdf", PDF_ONE, "application/pdf")),
                ("file", ("två;name.pdf", PDF_TWO, "application/pdf")),
            ],
            data={
                "sku": "SKU-1",
                "upc_ean": "5901234123457",
                "product_code": "A;B=C",
                "private_import": "true",
                "email": "person@example.com",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"id": "req-1"})
        self.assertEqual(
            self.seen["files"],
            [
                ("one.pdf", "application/pdf", PDF_ONE),
                ("två;name.pdf", "application/pdf", PDF_TWO),
            ],
        )
        self.assertEqual(self.seen["sku"], "SKU-1")
        self.assertEqual(self.seen["upc_ean"], "5901234123457")
        self.assertEqual(self.seen["product_code"], "A;B=C")
        self.assertIs(self.seen["private_import"], True)
        self.assertEqual(self.seen["email"], "person@example.com")
        self.assertIs(self.seen["fe"], True)

    def test_form_fields_keep_their_defaults(self):
        response = self.client.post(
            "/sds/upload/?fe=true",
            headers=KEY_HEADER,
            files=[("file", ("one.pdf", PDF_ONE, "application/pdf"))],
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.seen["sku"], "")
        self.assertIs(self.seen["private_import"], False)
        self.assertIsNone(self.seen["email"])

    def test_a_request_without_a_file_is_refused(self):
        response = self.client.post(
            "/sds/upload/",
            headers=KEY_HEADER,
            data={"sku": "SKU-1"},
            files=[("other", ("one.pdf", PDF_ONE, "application/pdf"))],
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.seen, {})


async def _form_must_not_run(_request, *args, **kwargs):
    raise AssertionError("the body was parsed")


class UploadGuardTest(unittest.TestCase):
    """Refusals that must happen before python-multipart sees the body."""

    def setUp(self):
        self.client = TestClient(app)
        self.calls = []

        async def upload_sds(_service, **kwargs):
            self.calls.append(len(kwargs["files"]))
            return SDSUploadRequestIdSchema(id="req-1")

        for patcher in (
            mock.patch.object(SDSService, "upload_sds", upload_sds),
            # 20 * 1000 + 25 * 33,792 = 864,800 bytes allowed per request.
            mock.patch.object(settings, "SDS_MAX_FILE_SIZE", 1000),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def no_parsing(self):
        return mock.patch.object(Request, "form", _form_must_not_run)

    def test_limit_is_derived_from_the_route_limits(self):
        self.assertEqual(max_upload_body_bytes(), 864_800)
        with mock.patch.object(settings, "SDS_MAX_FILE_SIZE", 5_242_880):
            self.assertEqual(max_upload_body_bytes(), 105_702_400)

    def test_the_largest_legitimate_upload_still_passes(self):
        files = [
            ("file", (f"f{i}.pdf", b"%" * 1000, "application/pdf"))
            for i in range(20)
        ]
        response = self.client.post(
            "/sds/upload/",
            headers=KEY_HEADER,
            files=files,
            data={"sku": "S" * 100, "email": "person@example.com"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.calls, [20])

    def test_oversized_content_length_is_refused_before_parsing(self):
        big = b"%" * 900_000
        with self.no_parsing():
            response = self.client.post(
                "/sds/upload/",
                headers=KEY_HEADER,
                files=[("file", ("big.pdf", big, "application/pdf"))],
            )
        self.assertEqual(response.status_code, 413, response.text)
        self.assertEqual(self.calls, [])

    def test_oversized_streamed_body_is_cut_off(self):
        def chunks():
            yield b"--b\r\n"
            yield b'Content-Disposition: form-data; name="sku"\r\n\r\n'
            for _ in range(20):
                yield b"x" * 65536

        response = self.client.post(
            "/sds/upload/",
            headers={
                **KEY_HEADER,
                "content-type": "multipart/form-data; boundary=b",
            },
            content=chunks(),
        )
        self.assertEqual(response.status_code, 413, response.text)
        self.assertEqual(self.calls, [])

    def test_body_split_over_many_receive_messages_is_counted(self):
        # TestClient joins the body into one ASGI message; drive the app
        # directly so each message is under the limit and only the sum
        # is over it.
        chunk = b"x" * 65536
        messages = [
            {
                "type": "http.request",
                "body": b"--b\r\nContent-Disposition: form-data; "
                b'name="sku"\r\n\r\n',
                "more_body": True,
            }
        ] + [
            {"type": "http.request", "body": chunk, "more_body": True}
            for _ in range(max_upload_body_bytes() // len(chunk) + 2)
        ]
        sent = []

        async def receive():
            if messages:
                return messages.pop(0)
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/sds/upload/",
            "raw_path": b"/sds/upload/",
            "root_path": "",
            "query_string": b"",
            "headers": [
                (KEY_HEADER_NAME, b"test-customer-key"),
                (b"content-type", b"multipart/form-data; boundary=b"),
            ],
            "client": ("127.0.0.1", 1),
            "server": ("testserver", 80),
        }
        asyncio.run(app(scope, receive, send))
        self.assertEqual(sent[0]["status"], 413)
        self.assertEqual(self.calls, [])

    def test_text_field_over_one_megabyte_is_refused(self):
        with mock.patch.object(settings, "SDS_MAX_FILE_SIZE", 5_242_880):
            response = self.client.post(
                "/sds/upload/",
                headers=KEY_HEADER,
                files=[("file", ("one.pdf", PDF_ONE, "application/pdf"))],
                data={"sku": "x" * (MAX_TEXT_PART_BYTES + 1)},
            )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("maximum size", response.json()["detail"])
        self.assertEqual(self.calls, [])

    def test_text_field_of_one_megabyte_is_accepted(self):
        with mock.patch.object(settings, "SDS_MAX_FILE_SIZE", 5_242_880):
            response = self.client.post(
                "/sds/upload/",
                headers=KEY_HEADER,
                files=[("file", ("one.pdf", PDF_ONE, "application/pdf"))],
                data={"sku": "x" * MAX_TEXT_PART_BYTES},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.calls, [1])

    def test_path_variants_routed_to_the_upload_are_guarded(self):
        # Starlette's `$` route regex also matches before a final newline.
        with self.no_parsing():
            response = self.client.post(
                "/sds/upload/%0A",
                headers={"origin": "https://attacker.example"},
                files=[("file", ("one.pdf", PDF_ONE, "application/pdf"))],
            )
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(self.calls, [])

    def test_request_without_key_or_allowed_origin_is_not_parsed(self):
        with self.no_parsing():
            response = self.client.post(
                "/sds/upload/",
                headers={"origin": "https://attacker.example"},
                files=[("file", ("one.pdf", PDF_ONE, "application/pdf"))],
            )
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(self.calls, [])

    def test_allowed_origin_without_key_still_works(self):
        with mock.patch.object(settings, "SDS_API_KEY", "server-key"):
            response = self.client.post(
                "/sds/upload/?fe=true",
                headers={"origin": settings.CORS_ORIGINS[0]},
                files=[("file", ("one.pdf", PDF_ONE, "application/pdf"))],
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.calls, [1])

    def test_urlencoded_body_is_refused_before_parsing(self):
        with self.no_parsing():
            response = self.client.post(
                "/sds/upload/",
                headers=KEY_HEADER,
                content=b"a=&" * 1000,
            )
            response_typed = self.client.post(
                "/sds/upload/",
                headers={
                    **KEY_HEADER,
                    "content-type": "application/x-www-form-urlencoded",
                },
                content=b"a=&" * 1000,
            )
        self.assertEqual(response.status_code, 415, response.text)
        self.assertEqual(response_typed.status_code, 415, response_typed.text)
        self.assertEqual(self.calls, [])

    def test_cors_preflight_is_not_blocked(self):
        response = self.client.options(
            "/sds/upload/",
            headers={
                "origin": settings.CORS_ORIGINS[0],
                "access-control-request-method": "POST",
                "access-control-request-headers": "content-type",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)


if __name__ == "__main__":
    unittest.main()
