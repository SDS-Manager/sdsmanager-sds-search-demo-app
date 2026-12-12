"""POST /sds/upload/ through the framework's multipart parser, and the
python-multipart version that parser runs on (DIMA-11408).

The upstream SDS API is an httpx MockTransport, as in
test_supplier_routes.
"""

import unittest
from importlib.metadata import version

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_supplier_routes as gateway

import httpx  # noqa: E402

# isort: on

# The first python-multipart release with no published advisory
# (CVE-2024-24762, CVE-2024-53981, CVE-2026-24486, CVE-2026-40347,
# CVE-2026-42561, CVE-2026-53539 and the Low ones are fixed by then).
# requirements.txt pins the version; this is the floor.
MIN_PYTHON_MULTIPART = (0, 0, 31)

PDF = b"%PDF-1.4\n%test\n"


def _release(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split(".")[:3])


class PythonMultipartVersionTest(unittest.TestCase):
    def test_installed_version_is_at_least_the_floor(self):
        installed = version("python-multipart")
        self.assertGreaterEqual(
            _release(installed),
            MIN_PYTHON_MULTIPART,
            f"python-multipart {installed} is below the floor",
        )


class SdsUploadRouteTest(gateway.GatewayTestCase):
    def test_multipart_upload_is_parsed_and_forwarded(self):
        stub = self.stub_upstream(httpx.Response(202, json={"id": "req-1"}))

        response = self.client.post(
            "/sds/upload/",
            params={"fe": "true"},
            files={"file": ("acetone.pdf", PDF, "application/pdf")},
            data={"sku": "A-1", "product_code": "P-9"},
            headers=gateway.KEY_HEADER,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": "req-1"})
        (upstream,) = stub.requests
        self.assertEqual(upstream.method, "POST")
        self.assertEqual(upstream.url.path, "/api/public/sds/upload/")
        body = upstream.content
        self.assertIn(b'name="file"; filename="acetone.pdf"', body)
        self.assertIn(PDF, body)
        self.assertIn(b'name="sku"\r\n\r\nA-1\r\n', body)
        self.assertIn(b'name="product_code"\r\n\r\nP-9\r\n', body)
