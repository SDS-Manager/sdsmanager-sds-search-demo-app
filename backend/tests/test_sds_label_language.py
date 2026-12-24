"""`label_language` on the SDS search, details and language versions
routes (DIMA-11886).

The gateway only forwards it: the upstream SDS API puts the language on
the `label_generator` links. The upstream is an httpx MockTransport, as
in test_supplier_routes.
"""

import json

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_supplier_routes as gateway

import httpx  # noqa: E402

# isort: on

LABEL_URL = "https://inventory.test/labelGenerator/?pdf_id=1&label_language=fi"
SDS = {"id": 1, "label_generator": LABEL_URL}


class SdsLabelLanguageTest(gateway.GatewayTestCase):
    def _post(self, path, body, upstream_json):
        stub = self.stub_upstream(httpx.Response(200, json=upstream_json))
        response = self.client.post(
            path, json=body, headers=gateway.KEY_HEADER
        )
        return response, stub

    def test_search_forwards_label_language(self):
        response, stub = self._post(
            "/sds/search/",
            {
                "search": "acetone",
                "language_code": "en",
                "label_language": "fi",
            },
            [SDS],
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]["label_generator"], LABEL_URL)
        sent = json.loads(stub.requests[0].content)
        self.assertEqual(sent["label_language"], "fi")
        # The language of the SDSs to find is a separate choice.
        self.assertEqual(sent["language_code"], "en")

    def test_details_forwards_label_language(self):
        response, stub = self._post(
            "/sds/details/",
            {"pdf_md5": "a" * 32, "label_language": "fi"},
            SDS,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["label_generator"], LABEL_URL)
        self.assertEqual(
            json.loads(stub.requests[0].content),
            {"pdf_md5": "a" * 32, "label_language": "fi"},
        )

    def test_language_versions_forwards_label_language(self):
        response, stub = self._post(
            "/sds/get-dif-language-versions/",
            {"pdf_md5": "a" * 32, "label_language": "fi"},
            [SDS],
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]["label_generator"], LABEL_URL)
        self.assertEqual(
            json.loads(stub.requests[0].content),
            {"pdf_md5": "a" * 32, "label_language": "fi"},
        )

    def test_not_sent_upstream_when_absent(self):
        for path, body, upstream_json in (
            ("/sds/search/", {"search": "acetone"}, [SDS]),
            ("/sds/details/", {"pdf_md5": "a" * 32}, SDS),
            ("/sds/get-dif-language-versions/", {"pdf_md5": "a" * 32}, [SDS]),
        ):
            with self.subTest(path=path):
                response, stub = self._post(path, body, upstream_json)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(
                    "label_language", json.loads(stub.requests[0].content)
                )

    def test_is_documented_only_where_it_has_an_effect(self):
        spec = self.client.get("/openapi.json").json()
        for path, documented in (
            ("/sds/search/", True),
            ("/sds/details/", True),
            ("/sds/get-dif-language-versions/", True),
            # Its answer has no `label_generator` link.
            ("/sds/newRevisionInfo/", False),
        ):
            with self.subTest(path=path):
                body = spec["paths"][path]["post"]["requestBody"]
                ref = body["content"]["application/json"]["schema"]["$ref"]
                schema = spec["components"]["schemas"][ref.split("/")[-1]]
                self.assertEqual(
                    "label_language" in schema["properties"], documented
                )

    def test_label_language_alone_does_not_identify_an_sds(self):
        for path in ("/sds/details/", "/sds/get-dif-language-versions/"):
            with self.subTest(path=path):
                response, stub = self._post(path, {"label_language": "fi"}, {})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(stub.requests, [])
