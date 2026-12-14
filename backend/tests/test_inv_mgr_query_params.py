"""Query parameters on every INV MGR API read route (DIMA-11408): only
the documented ones are accepted. An unknown parameter (the first
alphabetically), then a repeated one, is 400 INVALID_REQUEST naming it
as sent, with no upstream call; the key is checked first (401).

sdsadmin is an httpx MockTransport, as in test_inv_mgr_routes.
"""

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base

import httpx  # noqa: E402

from app.main import app  # noqa: E402

# isort: on

KEY_HEADER = base.KEY_HEADER
UPLOAD_ID = "3f1c2b9e-8d7a-4c6b-9e5f-1a2b3c4d5e6f"

# Every GET route: a concrete path, and exactly the query parameters it
# documents (with a value the gateway forwards).
GET_ROUTES = {
    "/inv-mgr/v1/me": ("me", {}),
    "/inv-mgr/v1/locations": ("locations", {"limit": "5", "cursor": "c1"}),
    "/inv-mgr/v1/products": (
        "products",
        {
            "locationId": "12",
            "search": "acetone",
            "hasNewerVersion": "true",
            "includeArchived": "false",
            "sku": "A-1",
            "ean": "123",
            "upc": "456",
            "externalSystemId": "ERP-9",
            "updatedAfter": "2026-01-01",
            "cursor": "c1",
            "limit": "5",
        },
    ),
    "/inv-mgr/v1/files/{token}": ("files/abc123", {}),
    "/inv-mgr/v1/products/uploads/{uploadId}": (
        f"products/uploads/{UPLOAD_ID}",
        {},
    ),
    "/inv-mgr/v1/sds-search": (
        "sds-search",
        {
            "search": "acetone",
            "languageCode": "en",
            "region": "EU",
            "minimumYear": "2020",
            "orderBy": "revisionDate",
        },
    ),
    "/inv-mgr/v1/sds-requests": (
        "sds-requests",
        {
            "locationId": "12",
            "status": "new",
            "updatedAfter": "2026-01-01",
            "cursor": "c1",
            "limit": "5",
        },
    ),
    "/inv-mgr/v1/sds-requests/{id}": ("sds-requests/9101", {}),
    "/inv-mgr/v1/product-lists": (
        "product-lists",
        {"cursor": "c1", "limit": "5"},
    ),
    "/inv-mgr/v1/product-lists/{id}": ("product-lists/501", {}),
    "/inv-mgr/v1/product-lists/{id}/items": (
        "product-lists/501/items",
        {"cursor": "c1", "limit": "5"},
    ),
    "/inv-mgr/v1/restricted-list-hits": (
        "restricted-list-hits",
        {
            "includeArchived": "true",
            "locationId": "12",
            "listId": "7",
            "privateListId": "3",
            "cursor": "c1",
            "limit": "5",
        },
    ),
    "/inv-mgr/v1/audit-logs": (
        "audit-logs",
        {
            "locationId": "12",
            "productId": "5501",
            "fromDate": "2026-01-01",
            "toDate": "2026-01-31",
            "cursor": "c1",
            "limit": "5",
        },
    ),
    "/inv-mgr/v1/risk-assessments": (
        "risk-assessments",
        {
            "status": "draft",
            "locationId": "12",
            "productId": "5501",
            "cursor": "c1",
            "limit": "5",
        },
    ),
    "/inv-mgr/v1/risk-assessments/{id}": ("risk-assessments/3101", {}),
    "/inv-mgr/v1/substitutions": (
        "substitutions",
        {
            "status": "consult",
            "locationId": "12",
            "productId": "5501",
            "cursor": "c1",
            "limit": "5",
        },
    ),
    "/inv-mgr/v1/substitutions/{id}": ("substitutions/401", {}),
}


def _invalid(field):
    return {"message": "INVALID_REQUEST", "details": {"field": field}}


class QueryParamsTest(base.InvMgrTestCase):
    def get(self, path, params, headers=KEY_HEADER, ip=None):
        return self.client.get(
            f"/inv-mgr/v1/{path}",
            params=params,
            headers={"X-Real-IP": ip or self.ip, **headers},
        )

    def test_every_get_route_is_covered(self):
        paths = app.openapi()["paths"]
        documented = {
            path
            for path, operations in paths.items()
            if path.startswith("/inv-mgr/") and "get" in operations
        }
        self.assertEqual(documented, set(GET_ROUTES))

    def test_openapi_lists_exactly_the_accepted_parameters(self):
        paths = app.openapi()["paths"]
        for route, (_, params) in GET_ROUTES.items():
            with self.subTest(route=route):
                query = {
                    parameter["name"]
                    for parameter in paths[route]["get"].get("parameters", [])
                    if parameter["in"] == "query"
                }
                self.assertEqual(query, set(params))

    def test_documented_parameters_reach_upstream(self):
        for route, (path, params) in GET_ROUTES.items():
            with self.subTest(route=route):
                stub = self.stub_upstream(httpx.Response(200, json={}))

                response = self.get(path, params)

                self.assertNotEqual(response.status_code, 400)
                self.assertEqual(len(stub.requests), 1)

    def test_unknown_parameter_is_400_without_upstream_call(self):
        for route, (path, params) in GET_ROUTES.items():
            with self.subTest(route=route):
                stub = self.stub_upstream()

                response = self.get(
                    path, {**params, "zeta": "1", "Alpha": "1", "beta": "1"}
                )

                self.assertEqual(response.status_code, 400)
                # First alphabetically, in the case the client sent.
                self.assertEqual(response.json(), _invalid("Alpha"))
                self.assertEqual(stub.requests, [])

    def test_snake_case_names_are_unknown(self):
        for path, name in (
            ("products", "location_id"),
            ("products", "include_archived"),
            ("sds-requests", "updated_after"),
            ("locations", "page_size"),
            ("restricted-list-hits", "private_list_id"),
            ("audit-logs", "from_date"),
            ("risk-assessments", "location_id"),
            ("substitutions", "product_id"),
        ):
            with self.subTest(path=path, name=name):
                stub = self.stub_upstream()

                response = self.get(path, {name: "1"})

                self.assertEqual(response.json(), _invalid(name))
                self.assertEqual(stub.requests, [])

    def test_repeated_parameter_is_400_without_upstream_call(self):
        for route, (path, params) in GET_ROUTES.items():
            for name in params:
                with self.subTest(route=route, name=name):
                    stub = self.stub_upstream()
                    query = [(key, value) for key, value in params.items()]
                    query.append((name, params[name]))

                    response = self.get(path, query)

                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json(), _invalid(name))
                    self.assertEqual(stub.requests, [])

    def test_unknown_parameter_is_named_before_a_repeated_one(self):
        stub = self.stub_upstream()

        response = self.get(
            "products", [("limit", "1"), ("limit", "2"), ("typo", "x")]
        )

        self.assertEqual(response.json(), _invalid("typo"))
        self.assertEqual(stub.requests, [])

    def test_key_is_checked_first(self):
        for number, (route, (path, _)) in enumerate(GET_ROUTES.items()):
            with self.subTest(route=route):
                stub = self.stub_upstream()

                # One address per route: the failed-key limit counts each
                # 401 per address.
                response = self.get(
                    path, {"typo": "1"}, headers={}, ip=f"192.0.2.{number}"
                )

                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["message"], "KEY_MISSING")
                self.assertEqual(stub.requests, [])

    def test_unknown_parameter_is_named_before_a_bad_path_id(self):
        for path in (
            "sds-requests/abc",
            "product-lists/abc",
            "product-lists/abc/items",
            "risk-assessments/abc",
            "substitutions/abc",
            "products/uploads/not-a-uuid",
            "files/a b",
        ):
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.get(path, {"typo": "1"})

                self.assertEqual(response.json(), _invalid("typo"))
                self.assertEqual(stub.requests, [])
