"""Contract tests of the INV MGR API library routes (DIMA-11408, slice 2):
GET /locations, GET /products, POST /products/sds, GET /files/{token}.

The upstream fixtures are copied field for field from the plan section
"sdsadmin responses (slice 2)". sdsadmin is an httpx MockTransport, as in
test_inv_mgr_routes.
"""

import copy
from unittest import mock

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base

import httpx  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.utils import decrypt_to_number  # noqa: E402

# isort: on

API_KEY = base.API_KEY
KEY_HEADER = base.KEY_HEADER
GATEWAY_SECRET = base.GATEWAY_SECRET
LEAK = base.LEAK
_envelope = base._envelope
UPSTREAM_PATH = "/api/public/inv-mgr-api/v1/"
# Shaped like a django.core.signing token; not a real one.
FILE_TOKEN = "eyJpIjo1NTAxfQ:1tXyZa:Ab-_c.D3"

LOCATIONS_UPSTREAM = {
    "items": [
        {
            "id": 12,
            "parent_id": 7,
            "name": "Room 1",
            "description": "",
            "created_date": "2026-01-31",
            "path": "Site > Building > Room 1",
            "locations_in_path": [
                {"id": 3, "parent_id": None, "name": "Site"},
                {"id": 7, "parent_id": 3, "name": "Building"},
                {"id": 12, "parent_id": 7, "name": "Room 1"},
            ],
        }
    ],
    "total_count": 1,
    "has_more": False,
    "next_cursor": None,
}
LOCATIONS_PUBLIC = {
    "items": [
        {
            "id": 12,
            "parentId": 7,
            "name": "Room 1",
            "description": "",
            "createdDate": "2026-01-31",
            "path": "Site > Building > Room 1",
            "locationsInPath": [
                {"id": 3, "parentId": None, "name": "Site"},
                {"id": 7, "parentId": 3, "name": "Building"},
                {"id": 12, "parentId": 7, "name": "Room 1"},
            ],
        }
    ],
    "totalCount": 1,
    "hasMore": False,
    "nextCursor": None,
}

PRODUCTS_UPSTREAM = {
    "items": [
        {
            "id": 5501,
            "sds_id": 285382,
            "product_name": "Acetone",
            "supplier": "Acme Chemicals",
            "product_code": "A-100",
            "sku": "SKU-1, SKU-2",
            "ean": "7340165034308",
            "upc": None,
            "external_system_id": "ERP-9",
            "revision_date": "2026-01-01",
            "language": "no",
            "location_id": 12,
            "signal_word": "Danger",
            "updated_at": "2026-03-01T08:00:00.123456Z",
            "is_archived": False,
            "has_newer_version": True,
            "newer_sds_id": 391204,
            "newer_revision_date": "2026-05-01",
            "is_hazardous": False,
        }
    ],
    "total_count": 1,
    "has_more": False,
    "next_cursor": None,
}
# Without the two SDS ids, which are tokens checked separately.
PRODUCT_ITEM_PUBLIC = {
    "id": 5501,
    "productName": "Acetone",
    "supplier": "Acme Chemicals",
    "productCode": "A-100",
    "sku": "SKU-1, SKU-2",
    "ean": "7340165034308",
    "upc": None,
    "externalSystemId": "ERP-9",
    "revisionDate": "2026-01-01",
    "language": "no",
    "locationId": 12,
    "signalWord": "Danger",
    "updatedAt": "2026-03-01T08:00:00.123456Z",
    "isArchived": False,
    "hasNewerVersion": True,
    "newerRevisionDate": "2026-05-01",
    "isHazardous": False,
}

SDS_UPSTREAM = [
    {
        "id": 5501,
        "sds_id": 285382,
        "product_name": "Acetone",
        "product_code": "A-100",
        "supplier": "Acme Chemicals",
        "supplier_address": "Street 1, 0150 Oslo, Norway",
        "supplier_phone": "+47 1",
        "supplier_email": "sds@example.test",
        "emergency_call_number": "113",
        "revision_date": "2026-01-01",
        "language": "no",
        "cas_number": ["67-64-1"],
        "ec_number": ["200-662-2"],
        "signal_word": "Danger",
        "intended_use": ["Solvent"],
        "hazard_statements": [
            {"code": "H225", "sentence": "Highly flammable liquid and vapour."}
        ],
        "precautionary_statements": [
            {"code": "P210", "sentence": "Keep away from heat."}
        ],
        "pictograms": ["GHS02", "GHS07"],
        "pdf_md5": "9e107d9d372bb6826bd81d3542a419d6",
        "section_data": [
            {
                "section_number": 2,
                "value": [{"tag": "hazard_text", "value": "Highly flammable"}],
            },
            {"section_number": 3, "value": []},
        ],
        "regulation_area": ["Europe"],
        "classification": ["CLP"],
        "conform_regulations": ["REACH"],
        "address": "Street 1, 0150 Oslo, Norway",
        "download_link": f"files/{FILE_TOKEN}/",
    }
]
# Without `sdsId` (a token) and `downloadLink` (depends on the base URL).
SDS_PUBLIC = {
    "id": 5501,
    "productName": "Acetone",
    "productCode": "A-100",
    "supplier": "Acme Chemicals",
    "supplierAddress": "Street 1, 0150 Oslo, Norway",
    "supplierPhone": "+47 1",
    "supplierEmail": "sds@example.test",
    "emergencyCallNumber": "113",
    "revisionDate": "2026-01-01",
    "language": "no",
    "casNumber": ["67-64-1"],
    "ecNumber": ["200-662-2"],
    "signalWord": "Danger",
    "intendedUse": ["Solvent"],
    "hazardStatements": [
        {"code": "H225", "sentence": "Highly flammable liquid and vapour."}
    ],
    "precautionaryStatements": [
        {"code": "P210", "sentence": "Keep away from heat."}
    ],
    "pictograms": ["GHS02", "GHS07"],
    "pdfMd5": "9e107d9d372bb6826bd81d3542a419d6",
    "sectionData": [
        {
            "sectionNumber": 2,
            "value": [{"tag": "hazard_text", "value": "Highly flammable"}],
        },
        {"sectionNumber": 3, "value": []},
    ],
    "regulationArea": ["Europe"],
    "classification": ["CLP"],
    "conformRegulations": ["REACH"],
    "address": "Street 1, 0150 Oslo, Norway",
}

# Parameters the inherited MCP list (or anything else) would read, which
# are not part of this API: 400 naming the first alphabetically, never
# forwarded.
NON_CONTRACT_PARAMS = {
    "department_id": "12",
    "language_code": "no",
    "region": "EU",
    "hazardous": "true",
    "chemical_regulation_list_ids": "1,2",
    "private_regulation_list_ids": "3",
    "location_id": "12",
    "has_newer_version": "true",
    "include_archived": "true",
    "external_system_id": "ERP-9",
    "updated_after": "2026-01-01",
    "page": "2",
    "page_size": "50",
}
FIRST_NON_CONTRACT_PARAM = min(NON_CONTRACT_PARAMS)


def _sds_id(token):
    return decrypt_to_number(token.encode(), settings.SECRET_KEY)


class LibraryRouteTestCase(base.InvMgrTestCase):
    def call(self, method, path, headers=None, **kwargs):
        headers = {"X-Real-IP": self.ip, **KEY_HEADER, **(headers or {})}
        return self.client.request(
            method, f"/inv-mgr/v1/{path}", headers=headers, **kwargs
        )

    def assert_upstream(self, request, method, path, query=None):
        self.assertEqual(request.method, method)
        self.assertEqual(request.url.path, UPSTREAM_PATH + path)
        self.assertEqual(dict(request.url.params), query or {})
        self.assertEqual(request.headers["INV-MGR-API-KEY"], API_KEY)
        self.assertEqual(request.headers["SDS-GATEWAY-AUTH"], GATEWAY_SECRET)
        self.assertNotIn("X-INV-MGR-API-KEY", request.headers)

    def with_secret(self):
        return mock.patch.object(
            settings, "SDS_GATEWAY_SECRET", GATEWAY_SECRET
        )


class LocationsRouteTest(LibraryRouteTestCase):
    def test_full_fixture_is_renamed_to_camel_case(self):
        stub = self.stub_upstream(httpx.Response(200, json=LOCATIONS_UPSTREAM))

        with self.with_secret():
            response = self.call(
                "GET", "locations", params={"limit": "50", "cursor": "c1"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), LOCATIONS_PUBLIC)
        self.assertEqual(len(stub.requests), 1)
        self.assert_upstream(
            stub.requests[0],
            "GET",
            "locations/",
            {"limit": "50", "cursor": "c1"},
        )

    def test_no_parameters_forwards_none(self):
        stub = self.stub_upstream(httpx.Response(200, json=LOCATIONS_UPSTREAM))

        with self.with_secret():
            self.call("GET", "locations")

        self.assert_upstream(stub.requests[0], "GET", "locations/", {})

    def test_non_contract_parameters_are_400_without_upstream_call(self):
        stub = self.stub_upstream()

        response = self.call(
            "GET", "locations", params={**NON_CONTRACT_PARAMS, "limit": 5}
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {
                "message": "INVALID_REQUEST",
                "details": {"field": FIRST_NON_CONTRACT_PARAM},
            },
        )
        self.assertEqual(stub.requests, [])

    def test_limit_is_left_to_upstream(self):
        for limit, body, details in (
            (
                "500",
                _envelope(
                    "INV_MGR_API_LIMIT_TOO_HIGH", field="limit", max=200
                ),
                {"message": "LIMIT_TOO_HIGH", "field": "limit", "max": 200},
            ),
            (
                "abc",
                _envelope("INV_MGR_API_INVALID_REQUEST", field="limit"),
                {"message": "INVALID_REQUEST", "field": "limit"},
            ),
        ):
            with self.subTest(limit=limit):
                stub = self.stub_upstream(httpx.Response(400, json=body))

                response = self.call(
                    "GET", "locations", params={"limit": limit}
                )

                self.assertEqual(
                    dict(stub.requests[0].url.params), {"limit": limit}
                )
                self.assertEqual(response.status_code, 400)
                message = details.pop("message")
                self.assertEqual(
                    response.json(), {"message": message, "details": details}
                )


class ProductsRouteTest(LibraryRouteTestCase):
    def test_full_fixture_is_renamed_and_sds_ids_are_encrypted(self):
        stub = self.stub_upstream(httpx.Response(200, json=PRODUCTS_UPSTREAM))

        with self.with_secret():
            response = self.call("GET", "products")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        item = body["items"][0]
        sds_id, newer_sds_id = item.pop("sdsId"), item.pop("newerSdsId")
        self.assertEqual(
            body,
            {
                "items": [PRODUCT_ITEM_PUBLIC],
                "totalCount": 1,
                "hasMore": False,
                "nextCursor": None,
            },
        )
        self.assertNotIn("285382", sds_id)
        self.assertEqual(_sds_id(sds_id), 285382)
        self.assertEqual(_sds_id(newer_sds_id), 391204)
        self.assert_upstream(stub.requests[0], "GET", "products/", {})

    def test_null_newer_sds_id_stays_null(self):
        upstream = copy.deepcopy(PRODUCTS_UPSTREAM)
        upstream["items"][0].update(
            has_newer_version=False,
            newer_sds_id=None,
            newer_revision_date=None,
        )
        self.stub_upstream(httpx.Response(200, json=upstream))

        item = self.call("GET", "products").json()["items"][0]

        self.assertIsNone(item["newerSdsId"])
        self.assertIsNone(item["newerRevisionDate"])
        self.assertIsNone(item["upc"])

    def test_every_public_parameter_maps_to_its_upstream_name(self):
        stub = self.stub_upstream(httpx.Response(200, json=PRODUCTS_UPSTREAM))

        with self.with_secret():
            self.call(
                "GET",
                "products",
                params={
                    "locationId": "12",
                    "search": "acetone",
                    "hasNewerVersion": "TRUE",
                    "includeArchived": " False ",
                    "sku": "SKU-1,SKU-2",
                    "ean": "7340165034308",
                    "upc": "0123",
                    "externalSystemId": "ERP-9",
                    "updatedAfter": "2026-03-01T08:00:00+01:00",
                    "cursor": "c1",
                    "limit": "200",
                },
            )

        self.assert_upstream(
            stub.requests[0],
            "GET",
            "products/",
            {
                "location_id": "12",
                "search": "acetone",
                "has_newer_version": "true",
                "include_archived": "false",
                "sku": "SKU-1,SKU-2",
                "ean": "7340165034308",
                "upc": "0123",
                "external_system_id": "ERP-9",
                "updated_after": "2026-03-01T08:00:00+01:00",
                "cursor": "c1",
                "limit": "200",
            },
        )

    def test_non_contract_parameters_are_400_without_upstream_call(self):
        stub = self.stub_upstream()

        response = self.call(
            "GET", "products", params={**NON_CONTRACT_PARAMS, "search": "x"}
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {
                "message": "INVALID_REQUEST",
                "details": {"field": FIRST_NON_CONTRACT_PARAM},
            },
        )
        self.assertEqual(stub.requests, [])

    def test_values_upstream_rejects_are_forwarded_and_mapped(self):
        for public, value, upstream_name in (
            ("hasNewerVersion", "yes", "has_newer_version"),
            ("includeArchived", "1", "include_archived"),
            ("locationId", "abc", "location_id"),
            ("updatedAfter", "01/31/2026", "updated_after"),
            ("externalSystemId", ",", "external_system_id"),
        ):
            with self.subTest(public=public):
                stub = self.stub_upstream(
                    httpx.Response(
                        400,
                        json=_envelope(
                            "INV_MGR_API_INVALID_REQUEST", field=upstream_name
                        ),
                    )
                )

                response = self.call("GET", "products", params={public: value})

                self.assertEqual(
                    dict(stub.requests[0].url.params), {upstream_name: value}
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": public},
                    },
                )

    def test_unknown_location_is_404_with_its_id(self):
        self.stub_upstream(
            httpx.Response(
                404, json=_envelope("INV_MGR_API_NOT_FOUND", ids=[99])
            )
        )

        response = self.call("GET", "products", params={"locationId": "99"})

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {"message": "ID_NOT_FOUND", "details": {"ids": [99]}},
        )


class ProductSdsRouteTest(LibraryRouteTestCase):
    def post_sds(self, **kwargs):
        return self.call("POST", "products/sds", **kwargs)

    def test_full_fixture_is_renamed_with_link_rewritten(self):
        stub = self.stub_upstream(httpx.Response(200, json=SDS_UPSTREAM))

        with self.with_secret(), mock.patch.object(
            settings, "PUBLIC_BASE_URL", ""
        ):
            response = self.post_sds(json={"ids": [5501, 5502]})

        self.assertEqual(response.status_code, 200)
        documents = response.json()
        self.assertEqual(len(documents), 1)
        document = documents[0]
        sds_id = document.pop("sdsId")
        link = document.pop("downloadLink")
        self.assertEqual(document, SDS_PUBLIC)
        self.assertEqual(_sds_id(sds_id), 285382)
        # No PUBLIC_BASE_URL: the request's own base URL.
        self.assertEqual(
            link, f"http://testserver/inv-mgr/v1/files/{FILE_TOKEN}"
        )
        upstream = stub.requests[0]
        self.assert_upstream(upstream, "POST", "products/sds/")
        self.assertEqual(
            httpx.Response(200, content=upstream.content).json(),
            {"ids": [5501, 5502]},
        )
        self.assertEqual(upstream.headers["Content-Type"], "application/json")

    def test_public_base_url_setting_builds_the_link(self):
        self.stub_upstream(httpx.Response(200, json=SDS_UPSTREAM))

        with mock.patch.object(
            settings, "PUBLIC_BASE_URL", "https://api.example.test/"
        ):
            response = self.post_sds(json={"ids": [5501]})

        self.assertEqual(
            response.json()[0]["downloadLink"],
            f"https://api.example.test/inv-mgr/v1/files/{FILE_TOKEN}",
        )

    def test_unexpected_link_is_null_and_not_logged(self):
        for link in (
            "https://files.internal/abc.pdf",
            "files/../me/",
            "files/a b/",
            None,
        ):
            with self.subTest(link=link):
                upstream = copy.deepcopy(SDS_UPSTREAM)
                upstream[0]["download_link"] = link
                self.stub_upstream(httpx.Response(200, json=upstream))

                with self.assertLogs("app.api.inv_mgr", "WARNING") as logs:
                    response = self.post_sds(json={"ids": [5501]})

                self.assertEqual(response.status_code, 200)
                self.assertIsNone(response.json()[0]["downloadLink"])
                if link:
                    self.assertNotIn(link, "\n".join(logs.output))

    def test_body_is_left_to_upstream(self):
        for kwargs, forwarded in (
            ({}, {"ids": None}),
            ({"json": {}}, {"ids": None}),
            ({"json": {"ids": []}}, {"ids": []}),
            (
                {"json": {"ids": ["5501", 1.0, True]}},
                {"ids": ["5501", 1.0, True]},
            ),
            ({"json": {"ids": "5501"}}, {"ids": "5501"}),
        ):
            with self.subTest(kwargs=kwargs):
                stub = self.stub_upstream(
                    httpx.Response(
                        400,
                        json=_envelope(
                            "INV_MGR_API_INVALID_REQUEST", field="ids"
                        ),
                    )
                )

                response = self.post_sds(**kwargs)

                self.assertEqual(
                    httpx.Response(
                        200, content=stub.requests[0].content
                    ).json(),
                    forwarded,
                )
                self.assertEqual(
                    response.json(),
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": "ids"},
                    },
                )

    def test_malformed_json_is_400_without_upstream_call(self):
        stub = self.stub_upstream()

        response = self.post_sds(
            content=b'{"ids": [1,',
            headers={"Content-Type": "application/json"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"message": "INVALID_REQUEST", "details": {}}
        )
        self.assertEqual(stub.requests, [])

    def test_upstream_errors_of_the_route(self):
        for body, status_code, public in (
            (
                _envelope("INV_MGR_API_IDS_MISSING"),
                400,
                {"message": "IDS_MISSING", "details": {}},
            ),
            (
                _envelope("INV_MGR_API_LIMIT_TOO_HIGH", field="ids", max=200),
                400,
                {
                    "message": "LIMIT_TOO_HIGH",
                    "details": {"field": "ids", "max": 200},
                },
            ),
            (
                _envelope("INV_MGR_API_NOT_FOUND", ids=[5502, 7]),
                404,
                {"message": "ID_NOT_FOUND", "details": {"ids": [5502, 7]}},
            ),
        ):
            with self.subTest(code=body["error_code"]):
                self.stub_upstream(httpx.Response(status_code, json=body))

                response = self.post_sds(json={"ids": [5501, 5502, 7]})

                self.assertEqual(response.status_code, status_code)
                self.assertEqual(response.json(), public)
                self.assertNotIn(LEAK, response.text)


class ClosingStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self):
        self.closed = True


class FileRouteTest(LibraryRouteTestCase):
    def get_file(self, token=FILE_TOKEN, **kwargs):
        return self.call("GET", f"files/{token}", **kwargs)

    def test_streams_the_pdf_with_two_headers_only(self):
        stream = ClosingStream([b"%PDF-1.7\n", b"body", b"%%EOF"])
        stub = self.stub_upstream(
            httpx.Response(
                200,
                headers={
                    "Content-Type": "application/pdf",
                    "Content-Disposition": 'attachment; filename="Acetone.pdf"',
                    "Set-Cookie": "sessionid=x",
                    "X-Frame-Options": "DENY",
                    "Server": "upstream",
                },
                stream=stream,
            )
        )

        with self.with_secret():
            response = self.get_file()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"%PDF-1.7\nbody%%EOF")
        self.assertEqual(response.headers["Content-Type"], "application/pdf")
        self.assertEqual(
            response.headers["Content-Disposition"],
            'attachment; filename="Acetone.pdf"',
        )
        for name in ("Set-Cookie", "X-Frame-Options", "Server"):
            self.assertNotIn(name, response.headers)
        self.assertTrue(stream.closed)
        self.assert_upstream(stub.requests[0], "GET", f"files/{FILE_TOKEN}/")

    def test_bad_token_never_reaches_upstream(self):
        for token in (
            "a%20b",
            "a$b",
            "x" * 1025,
            ".",
            "..",
            "...",
            "%2E%2E",
            "abc%2Fdef",
            "t%3Fq=1",
        ):
            with self.subTest(token=token):
                stub = self.stub_upstream()

                response = self.get_file(token)

                self.assertEqual(response.status_code, 404)
                # The HTTP client resolves `files/..` to /inv-mgr/v1/, a
                # path with no route: NOT_FOUND.
                message = "NOT_FOUND" if token == ".." else "ID_NOT_FOUND"
                self.assertEqual(
                    response.json(), {"message": message, "details": {}}
                )
                self.assertEqual(stub.requests, [])

    def test_longest_valid_token_is_forwarded(self):
        token = "A" * 1024
        stub = self.stub_upstream(
            httpx.Response(
                200, headers={"Content-Type": "application/pdf"}, content=b"x"
            )
        )

        response = self.get_file(token)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            stub.requests[0].url.path, f"{UPSTREAM_PATH}files/{token}/"
        )

    def test_key_is_required_before_the_token_is_checked(self):
        stub = self.stub_upstream()

        response = self.client.get(
            f"/inv-mgr/v1/files/{FILE_TOKEN}", headers={"X-Real-IP": self.ip}
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["message"], "KEY_MISSING")
        self.assertEqual(stub.requests, [])

    def test_upstream_json_errors_are_mapped(self):
        for status_code, body, public_status, public, retry_after in (
            (
                404,
                _envelope("INV_MGR_API_NOT_FOUND"),
                404,
                {"message": "ID_NOT_FOUND", "details": {}},
                None,
            ),
            (
                503,
                _envelope("INV_MGR_API_FILE_UNAVAILABLE"),
                503,
                {"message": "UNAVAILABLE", "details": {}},
                "30",
            ),
            (
                403,
                _envelope("INV_MGR_API_KEY_INACTIVE", reason="suspended"),
                403,
                {
                    "message": "KEY_INACTIVE",
                    "details": {"reason": "suspended"},
                },
                None,
            ),
        ):
            with self.subTest(code=body["error_code"]):
                headers = {"Retry-After": retry_after} if retry_after else {}
                self.stub_upstream(
                    httpx.Response(status_code, json=body, headers=headers)
                )

                response = self.get_file()

                self.assertEqual(response.status_code, public_status)
                self.assertEqual(response.json(), public)
                self.assertEqual(
                    response.headers.get("Retry-After"), retry_after
                )
                self.assertNotIn(LEAK, response.text)

    def test_connection_error_is_unavailable(self):
        self.stub_upstream(httpx.ConnectError("refused"))

        response = self.get_file()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(), {"message": "UNAVAILABLE", "details": {}}
        )


class NewErrorRowsTest(LibraryRouteTestCase):
    def test_every_new_row(self):
        for upstream_status, body, status_code, message, details in (
            (
                403,
                _envelope("INV_MGR_API_GATEWAY_REQUIRED"),
                503,
                "UNAVAILABLE",
                {},
            ),
            (404, _envelope("INV_MGR_API_NOT_FOUND"), 404, "ID_NOT_FOUND", {}),
            (
                404,
                _envelope("INV_MGR_API_NOT_FOUND", ids=[3]),
                404,
                "ID_NOT_FOUND",
                {"ids": [3]},
            ),
            (
                400,
                _envelope("INV_MGR_API_IDS_MISSING"),
                400,
                "IDS_MISSING",
                {},
            ),
            (
                400,
                _envelope(
                    "INV_MGR_API_LIMIT_TOO_HIGH", field="limit", max=200
                ),
                400,
                "LIMIT_TOO_HIGH",
                {"field": "limit", "max": 200},
            ),
            (
                400,
                _envelope("INV_MGR_API_INVALID_REQUEST", field="cursor"),
                400,
                "INVALID_REQUEST",
                {"field": "cursor"},
            ),
            (
                400,
                _envelope("INV_MGR_API_INVALID_REQUEST", field="location_id"),
                400,
                "INVALID_REQUEST",
                {"field": "locationId"},
            ),
            (
                400,
                _envelope("VALIDATION_ERROR", field="updated_after"),
                400,
                "INVALID_REQUEST",
                {"field": "updatedAfter"},
            ),
            (
                400,
                _envelope("DEFAULT_BAD_REQUEST"),
                400,
                "INVALID_REQUEST",
                {},
            ),
            (
                400,
                _envelope("SOMETHING_NEW", field="has_newer_version"),
                400,
                "INVALID_REQUEST",
                {"field": "hasNewerVersion"},
            ),
            (504, _envelope("DATABASE_UNAVAILABLE"), 503, "UNAVAILABLE", {}),
            (503, _envelope("DATABASE_UNAVAILABLE"), 503, "UNAVAILABLE", {}),
            (
                503,
                _envelope("INV_MGR_API_FILE_UNAVAILABLE"),
                503,
                "UNAVAILABLE",
                {},
            ),
        ):
            with self.subTest(code=body["error_code"], status=upstream_status):
                self.stub_upstream(httpx.Response(upstream_status, json=body))

                response = self.call("GET", "locations")

                self.assertEqual(response.status_code, status_code)
                self.assertEqual(
                    response.json(), {"message": message, "details": details}
                )
                self.assertNotIn(LEAK, response.text)

    def test_retry_after_passes_on_unavailable_rows(self):
        for upstream_status, code in (
            (504, "DATABASE_UNAVAILABLE"),
            (503, "INV_MGR_API_FILE_UNAVAILABLE"),
        ):
            with self.subTest(code=code):
                self.stub_upstream(
                    httpx.Response(
                        upstream_status,
                        json=_envelope(code),
                        headers={"Retry-After": "12"},
                    )
                )

                response = self.call("GET", "locations")

                self.assertEqual(response.headers.get("Retry-After"), "12")

    def test_gateway_required_is_logged_as_error_with_code_only(self):
        self.stub_upstream(
            httpx.Response(403, json=_envelope("INV_MGR_API_GATEWAY_REQUIRED"))
        )

        with self.with_secret(), self.assertLogs(
            "app.exceptions.inv_mgr", "ERROR"
        ) as logs:
            response = self.call("GET", "locations")

        self.assertEqual(response.status_code, 503)
        self.assertEqual([r.levelname for r in logs.records], ["ERROR"])
        output = "\n".join(logs.output)
        self.assertIn("INV_MGR_API_GATEWAY_REQUIRED", output)
        for secret in (API_KEY, GATEWAY_SECRET, LEAK):
            self.assertNotIn(secret, output)

    def test_gateway_required_does_not_count_as_a_failed_key(self):
        limit = int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])
        for _ in range(limit + 1):
            self.stub_upstream(
                httpx.Response(
                    403, json=_envelope("INV_MGR_API_GATEWAY_REQUIRED")
                )
            )
            response = self.call("GET", "locations")

        self.assertEqual(response.status_code, 503)


# The /sds part of the schema, read before slice 2's routes were added:
# path -> method -> documented response codes.
SDS_PATHS_BEFORE = {
    "/sds/details/": {"post": ["200", "422"]},
    "/sds/get-dif-language-versions/": {"post": ["200", "422"]},
    "/sds/getExtractionStatus/": {"get": ["200", "422"]},
    "/sds/multipleDetails/": {"post": ["200", "422"]},
    "/sds/multipleNewRevisionInfo/": {"post": ["200", "422"]},
    "/sds/newRevisionInfo/": {"post": ["200", "422"]},
    "/sds/safetyInformationSummary/": {"post": ["200", "422"]},
    "/sds/search/": {"post": ["200", "422"]},
    "/sds/supplierImport/": {"post": ["202", "422"]},
    "/sds/supplierSearch/": {"post": ["200", "422"]},
    "/sds/upload/": {"post": ["200", "422"]},
}
INV_MGR_PATHS = {
    "/inv-mgr/v1/me": {"get"},
    "/inv-mgr/v1/locations": {"get", "post"},
    "/inv-mgr/v1/products": {"get"},
    "/inv-mgr/v1/products/sds": {"post"},
    "/inv-mgr/v1/files/{token}": {"get"},
    # Writes (slice 3a).
    "/inv-mgr/v1/locations/{id}": {"patch"},
    "/inv-mgr/v1/products/{id}": {"patch"},
    "/inv-mgr/v1/products/{id}/move": {"post"},
    "/inv-mgr/v1/products/{id}/copy": {"post"},
    "/inv-mgr/v1/products/{id}/archive": {"post"},
    "/inv-mgr/v1/products/{id}/restore": {"post"},
    # Add by SDS id, use or dismiss the newer SDS (slice 3b, part 1).
    "/inv-mgr/v1/products/by-sds-id": {"post"},
    "/inv-mgr/v1/products/{id}/use-newer-sds": {"post"},
    "/inv-mgr/v1/products/{id}/dismiss-newer-sds": {"post"},
    # Add by URL or PDF, upload status (slice 3b, part 2).
    "/inv-mgr/v1/products/by-url": {"post"},
    "/inv-mgr/v1/products/by-pdf": {"post"},
    "/inv-mgr/v1/products/uploads/{uploadId}": {"get"},
    # Global search (slice 3c).
    "/inv-mgr/v1/sds-search": {"get"},
    # SDS requests and product lists (slice 4a); create (slice 4b).
    "/inv-mgr/v1/sds-requests": {"get", "post"},
    "/inv-mgr/v1/sds-requests/{id}": {"get"},
    # Match an SDS request (slice 4b).
    "/inv-mgr/v1/sds-requests/{id}/match": {"post"},
    # Upload a product list (slice 4e).
    "/inv-mgr/v1/product-lists": {"get", "post"},
    "/inv-mgr/v1/product-lists/{id}": {"get"},
    "/inv-mgr/v1/product-lists/{id}/items": {"get"},
    # Restricted-list hits and the audit log (slice 4c).
    "/inv-mgr/v1/restricted-list-hits": {"get"},
    "/inv-mgr/v1/audit-logs": {"get"},
    # Risk assessments and substitutions (slice 4d).
    "/inv-mgr/v1/risk-assessments": {"get"},
    "/inv-mgr/v1/risk-assessments/{id}": {"get"},
    "/inv-mgr/v1/substitutions": {"get"},
    "/inv-mgr/v1/substitutions/{id}": {"get"},
}


class LibraryOpenAPITest(LibraryRouteTestCase):
    def schema(self):
        return self.client.get("/openapi.json").json()

    def test_every_inv_mgr_route_without_422(self):
        paths = self.schema()["paths"]

        inv_mgr = {
            path: set(operations)
            for path, operations in paths.items()
            if path.startswith("/inv-mgr/")
        }
        self.assertEqual(inv_mgr, INV_MGR_PATHS)
        for path, methods in INV_MGR_PATHS.items():
            for method in methods:
                with self.subTest(path=path):
                    operation = paths[path][method]
                    self.assertNotIn("422", operation["responses"])
                    self.assertEqual(operation["tags"], ["INV MGR API"])
                    self.assertTrue(operation["summary"])
                    self.assertTrue(operation["description"])
                    for code in ("400", "401", "403", "429", "503"):
                        self.assertIn(code, operation["responses"])

    def test_sds_paths_are_unchanged(self):
        paths = self.schema()["paths"]

        sds = {
            path: {
                method: sorted(operation["responses"])
                for method, operation in operations.items()
            }
            for path, operations in paths.items()
            if path.startswith("/sds")
        }
        self.assertEqual(sds, SDS_PATHS_BEFORE)

    def test_routes_with_ids_or_tokens_document_404(self):
        paths = self.schema()["paths"]

        for path, method in (
            ("/inv-mgr/v1/products", "get"),
            ("/inv-mgr/v1/products/sds", "post"),
            ("/inv-mgr/v1/files/{token}", "get"),
        ):
            with self.subTest(path=path):
                self.assertIn("404", paths[path][method]["responses"])

    def test_models_and_examples(self):
        schema = self.schema()
        paths = schema["paths"]

        def ok(path, method):
            return paths[path][method]["responses"]["200"]["content"]

        products = ok("/inv-mgr/v1/products", "get")["application/json"]
        item = products["example"]["items"][0]
        self.assertEqual(
            set(item), set(PRODUCT_ITEM_PUBLIC) | {"sdsId", "newerSdsId"}
        )
        documents = ok("/inv-mgr/v1/products/sds", "post")["application/json"]
        self.assertEqual(
            set(documents["example"][0]),
            set(SDS_PUBLIC) | {"sdsId", "downloadLink"},
        )
        self.assertEqual(documents["schema"]["type"], "array")
        locations = ok("/inv-mgr/v1/locations", "get")["application/json"]
        self.assertEqual(
            set(locations["example"]["items"][0]),
            set(LOCATIONS_PUBLIC["items"][0]),
        )
        self.assertIn(
            "application/pdf", ok("/inv-mgr/v1/files/{token}", "get")
        )
        body = paths["/inv-mgr/v1/products/sds"]["post"]["requestBody"]
        self.assertEqual(
            body["content"]["application/json"]["schema"]["properties"]["ids"][
                "type"
            ],
            "array",
        )
        params = {
            param["name"]: param["schema"]["type"]
            for param in paths["/inv-mgr/v1/products"]["get"]["parameters"]
        }
        self.assertEqual(params["limit"], "integer")
        self.assertEqual(params["locationId"], "integer")
        self.assertEqual(params["hasNewerVersion"], "boolean")
        self.assertEqual(params["includeArchived"], "boolean")
        self.assertNotIn("location_id", params)
