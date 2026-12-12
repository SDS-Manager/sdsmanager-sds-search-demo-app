"""POST /sds/upload/ reads its multipart body with python-multipart.

Pins the parser to a release with no published advisory (DIMA-11482)
and checks that files and form fields still reach the service unchanged.
The service is replaced by a mock, so these tests run offline:
`python -m unittest discover -s tests -t .`
"""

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

from app.main import app  # noqa: E402
from app.schemas.sds import SDSUploadRequestIdSchema  # noqa: E402
from app.services.sds_service import SDSService  # noqa: E402

KEY_HEADER = {"X-SDS-SEARCH-ACCESS-API-KEY": "test-customer-key"}
# The first python-multipart release with no published advisory.
MINIMUM_PARSER_VERSION = (0, 0, 31)
PDF_ONE = b"%PDF-1.4 first file"
PDF_TWO = b"%PDF-1.4 second file \x00\xff\r\n--not-a-boundary"


class ParserVersionTest(unittest.TestCase):
    def test_parser_is_a_release_without_published_advisories(self):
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
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.seen, {})


if __name__ == "__main__":
    unittest.main()
