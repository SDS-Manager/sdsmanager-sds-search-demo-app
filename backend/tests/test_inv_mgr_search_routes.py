"""Contract tests of the INV MGR API global search (DIMA-11408, slice 3c):
GET /sds-search, and the search balance on GET /me.

The upstream fixtures follow the plan section "sdsadmin responses (slice
3c)" and sdsadmin's inv_mgr_api/search_views.py and search_balance.py.
sdsadmin is an httpx MockTransport, as in test_inv_mgr_routes.
"""

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base
from tests import test_inv_mgr_library_routes as library

import httpx  # noqa: E402

from app.core.config import settings  # noqa: E402

# isort: on

API_KEY = base.API_KEY
KEY_HEADER = base.KEY_HEADER
LEAK = base.LEAK
_envelope = base._envelope
_sds_id = library._sds_id
SEARCH_PATH = "/inv-mgr/v1/sds-search"

SEARCH_UPSTREAM = {
    "items": [
        {
            "sds_id": 285382,
            "product_name": "Acetone",
            "supplier": "Acme Chemicals",
            "revision_date": "2026-01-01",
            "language": "en",
            "product_code": "A-100",
        },
        {
            "sds_id": 391204,
            "product_name": "Acetone technical",
            "supplier": None,
            "revision_date": None,
            "language": None,
            "product_code": None,
        },
    ]
}
# Without `sdsId` (a token, checked separately).
SEARCH_ITEMS_PUBLIC = [
    {
        "productName": "Acetone",
        "supplier": "Acme Chemicals",
        "revisionDate": "2026-01-01",
        "language": "en",
        "productCode": "A-100",
    },
    {
        "productName": "Acetone technical",
        "supplier": None,
        "revisionDate": None,
        "language": None,
        "productCode": None,
    },
]
# What an MCP serializer would add: never published.
NOT_PUBLISHED = {
    "id": 777001,
    "link_to_public_view": "https://sdsmanager.com/public/view/tok123",
    "link_to_discovery": "https://sdsmanager.com/discovery/285382",
    "related_language": [{"sds_id": 285383, "language": "no"}],
    "cas_no": "67-64-1",
    "sections": {"2": "Highly flammable"},
}
ALL_PARAMS = {
    "search": "acetone",
    "languageCode": "en",
    "region": "EU",
    "minimumYear": "2020",
    "orderBy": "revisionDate",
}
SEARCH_PARAMS_PUBLIC = tuple(ALL_PARAMS)
ALL_PARAMS_UPSTREAM = {
    "search": "acetone",
    "language_code": "en",
    "region": "EU",
    "minimum_year": "2020",
    "order_by": "sds_pdf_revision_date",
}

BALANCE_UPSTREAM = {
    "global_search_limit": 2000,
    "global_search_remaining": 1988,
    "global_search_resets_at": "2027-01-01T00:00:00Z",
    "global_search_staff_grant": 2000,
    "global_search_staff_grant_ends_on": "2026-12-31",
}
BALANCE_PUBLIC = {
    "globalSearchLimit": 2000,
    "globalSearchRemaining": 1988,
    "globalSearchResetsAt": "2027-01-01T00:00:00Z",
    "globalSearchStaffGrant": 2000,
    "globalSearchStaffGrantEndsOn": "2026-12-31",
}


def _limit():
    return int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])


class SearchRouteTestCase(library.LibraryRouteTestCase):
    def search(self, params=None, headers=None):
        return self.call("GET", "sds-search", params=params, headers=headers)


class SdsSearchForwardingTest(SearchRouteTestCase):
    def test_every_parameter_is_renamed_and_sent_with_both_headers(self):
        stub = self.stub_upstream(httpx.Response(200, json=SEARCH_UPSTREAM))

        with self.with_secret():
            response = self.search(ALL_PARAMS)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(stub.requests), 1)
        self.assert_upstream(
            stub.requests[0], "GET", "sds-search/", ALL_PARAMS_UPSTREAM
        )

    def test_only_the_parameters_sent_are_forwarded(self):
        stub = self.stub_upstream(httpx.Response(200, json=SEARCH_UPSTREAM))

        with self.with_secret():
            self.search({"search": "acetone"})

        self.assert_upstream(
            stub.requests[0], "GET", "sds-search/", {"search": "acetone"}
        )

    def test_values_are_left_to_upstream_and_its_field_is_public(self):
        for public, value, upstream_name in (
            ("search", "  * ", "search"),
            ("languageCode", "xx", "language_code"),
            ("region", "Mars", "region"),
            ("minimumYear", "20x0", "minimum_year"),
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
                params = {"search": "acetone", public: value}

                response = self.search(params)

                expected = {"search": "acetone", upstream_name: value}
                self.assertEqual(dict(stub.requests[0].url.params), expected)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": public},
                    },
                )

    def test_unknown_parameter_is_400_without_upstream_call(self):
        for name in (
            "page",
            "page_size",
            "pageSize",
            "limit",
            "cursor",
            "scope",
            "department_id",
            "extend_info",
            # sdsadmin's names are not this API's.
            "language_code",
            "minimum_year",
            "order_by",
            "Search",
        ):
            with self.subTest(name=name):
                stub = self.stub_upstream()

                response = self.search({"search": "acetone", name: "2"})

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {"message": "INVALID_REQUEST", "details": {"field": name}},
                )
                self.assertEqual(stub.requests, [])

    def test_order_by_takes_public_names_only(self):
        for value, upstream in (
            ("revisionDate", "sds_pdf_revision_date"),
            ("productName", "sds_pdf_product_name"),
        ):
            with self.subTest(value=value):
                stub = self.stub_upstream(
                    httpx.Response(200, json=SEARCH_UPSTREAM)
                )

                with self.with_secret():
                    response = self.search(
                        {"search": "acetone", "orderBy": value}
                    )

                self.assertEqual(response.status_code, 200)
                self.assert_upstream(
                    stub.requests[0],
                    "GET",
                    "sds-search/",
                    {"search": "acetone", "order_by": upstream},
                )
        # sdsadmin's own values and anything else are not this API's.
        for value in ("sds_pdf_revision_date", "supplier", ""):
            with self.subTest(value=value):
                stub = self.stub_upstream()

                response = self.search({"search": "acetone", "orderBy": value})

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": "orderBy"},
                    },
                )
                self.assertEqual(stub.requests, [])

    def test_first_unknown_parameter_alphabetically_is_named(self):
        stub = self.stub_upstream()

        response = self.search({"page": "2", "cursor": "c", "search": "x"})

        self.assertEqual(response.json()["details"], {"field": "cursor"})
        self.assertEqual(stub.requests, [])

    def test_unknown_parameter_is_named_before_a_missing_search(self):
        stub = self.stub_upstream()

        response = self.search({"page": "2"})

        self.assertEqual(response.json()["details"], {"field": "page"})
        self.assertEqual(stub.requests, [])

    def test_repeated_parameter_is_400_without_upstream_call(self):
        for name in SEARCH_PARAMS_PUBLIC:
            with self.subTest(name=name):
                stub = self.stub_upstream()
                query = [("search", "acetone"), (name, "a"), (name, "b")]
                if name == "search":
                    query = [("search", "a"), ("search", "b")]

                response = self.search(query)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {"message": "INVALID_REQUEST", "details": {"field": name}},
                )
                self.assertEqual(stub.requests, [])

    def test_missing_search_is_400_without_upstream_call(self):
        stub = self.stub_upstream()

        response = self.search({"languageCode": "en"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"message": "INVALID_REQUEST", "details": {"field": "search"}},
        )
        self.assertEqual(stub.requests, [])

    def test_key_is_checked_before_the_parameters(self):
        stub = self.stub_upstream()

        response = self.client.get(
            SEARCH_PATH,
            params={"page": "2"},
            headers={"X-Real-IP": self.ip},
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["message"], "KEY_MISSING")
        self.assertEqual(stub.requests, [])


class SdsSearchResponseTest(SearchRouteTestCase):
    def test_items_are_camel_case_with_opaque_sds_ids(self):
        self.stub_upstream(httpx.Response(200, json=SEARCH_UPSTREAM))

        response = self.search({"search": "acetone"})

        body = response.json()
        self.assertEqual(set(body), {"items"})
        tokens = [item.pop("sdsId") for item in body["items"]]
        self.assertEqual(body["items"], SEARCH_ITEMS_PUBLIC)
        self.assertEqual(
            [_sds_id(token) for token in tokens], [285382, 391204]
        )
        for token in tokens:
            self.assertFalse(token.isdigit())

    def test_no_raw_sds_integer_and_no_url_reaches_the_client(self):
        upstream = {
            "items": [
                {**item, **NOT_PUBLISHED} for item in SEARCH_UPSTREAM["items"]
            ],
            "total_count": 2,
            "next_cursor": "c2",
            "has_more": True,
        }
        self.stub_upstream(httpx.Response(200, json=upstream))

        response = self.search({"search": "acetone"})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), {"items"})
        for item in body["items"]:
            self.assertEqual(
                set(item),
                {
                    "sdsId",
                    "productName",
                    "supplier",
                    "revisionDate",
                    "language",
                    "productCode",
                },
            )
        text = response.text
        for raw in ("285382", "285383", "391204", "777001"):
            self.assertNotIn(raw, text)
        for url_like in ("http", "://", "www.", "/public/", "discovery"):
            self.assertNotIn(url_like, text)

    def test_no_hits_is_an_empty_list(self):
        self.stub_upstream(httpx.Response(200, json={"items": []}))

        response = self.search({"search": "zzzz"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"items": []})


class SdsSearchErrorTest(SearchRouteTestCase):
    def error(self, status_code, body, headers=None):
        self.stub_upstream(
            httpx.Response(status_code, json=body, headers=headers)
        )
        response = self.search({"search": "acetone"})
        self.assertNotIn(LEAK, response.text)
        return response

    def test_spent_balance_is_409_with_reset_and_limit(self):
        response = self.error(
            409,
            _envelope(
                "INV_MGR_API_SEARCH_QUOTA_EXCEEDED",
                resets_at="2027-01-01T00:00:00Z",
                limit=100,
                # not part of the contract: must not be passed on
                used=100,
            ),
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json(),
            {
                "message": "SEARCH_QUOTA_EXCEEDED",
                "details": {
                    "resetsAt": "2027-01-01T00:00:00Z",
                    "limit": 100,
                },
            },
        )
        self.assertNotIn("Retry-After", response.headers)

    def test_spent_balance_without_extras_keeps_the_fields_null(self):
        for extra in (
            {},
            {"resets_at": "", "limit": "100", "used": True},
            {"resets_at": 7, "limit": None, "used": 1.5},
        ):
            with self.subTest(extra=extra):
                response = self.error(
                    409,
                    _envelope("INV_MGR_API_SEARCH_QUOTA_EXCEEDED", **extra),
                )

                self.assertEqual(
                    response.json()["details"],
                    {"resetsAt": None, "limit": None},
                )

    def test_search_backend_down_is_503_unavailable(self):
        response = self.error(503, _envelope("INV_MGR_API_SEARCH_UNAVAILABLE"))

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(), {"message": "UNAVAILABLE", "details": {}}
        )

    def test_search_backend_retry_after_passes_when_sent(self):
        response = self.error(
            503,
            _envelope("INV_MGR_API_SEARCH_UNAVAILABLE"),
            headers={"Retry-After": "5"},
        )

        self.assertEqual(response.headers.get("Retry-After"), "5")

    def test_search_burst_is_429_naming_search_minute(self):
        response = self.error(
            429,
            _envelope("INV_MGR_API_RATE_LIMITED", limit="search_minute"),
            headers={"Retry-After": "17"},
        )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.json(),
            {"message": "RATE_LIMITED", "details": {"limit": "search_minute"}},
        )
        self.assertEqual(response.headers.get("Retry-After"), "17")

    def test_repeat_window_store_down_is_503(self):
        response = self.error(
            503,
            _envelope("INV_MGR_API_RATE_LIMIT_UNAVAILABLE"),
            headers={"Retry-After": "1"},
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["message"], "UNAVAILABLE")
        self.assertEqual(response.headers.get("Retry-After"), "1")

    def test_scope_and_trial_refusals(self):
        for body, status_code, expected in (
            (
                _envelope(
                    "INV_MGR_API_SCOPE_REQUIRED",
                    required_scope="global_search:read",
                ),
                403,
                {
                    "message": "SCOPE_REQUIRED",
                    "details": {"requiredScope": "global_search:read"},
                },
            ),
            (
                _envelope("MCP_TRIAL_NOT_INCLUDED"),
                403,
                {"message": "PLAN_REQUIRED", "details": {}},
            ),
        ):
            with self.subTest(code=body["error_code"]):
                response = self.error(status_code, body)

                self.assertEqual(response.status_code, status_code)
                self.assertEqual(response.json(), expected)


class SdsSearchFailedKeyGuardTest(SearchRouteTestCase):
    """The three errors sdsadmin raises after it accepted the key never
    count against the failed-key limit."""

    def test_post_key_check_errors_do_not_lock_the_key_out(self):
        for index, (status_code, body) in enumerate(
            (
                (
                    409,
                    _envelope(
                        "INV_MGR_API_SEARCH_QUOTA_EXCEEDED",
                        resets_at="2027-01-01T00:00:00Z",
                        limit=100,
                        used=100,
                    ),
                ),
                (503, _envelope("INV_MGR_API_SEARCH_UNAVAILABLE")),
                (
                    429,
                    _envelope(
                        "INV_MGR_API_RATE_LIMITED", limit="search_minute"
                    ),
                ),
            )
        ):
            with self.subTest(code=body["error_code"]):
                self.ip = f"198.51.100.{120 + index}"
                limit = _limit()
                stub = self.stub_upstream(
                    *[
                        httpx.Response(status_code, json=body)
                        for _ in range(limit + 1)
                    ],
                    httpx.Response(200, json=SEARCH_UPSTREAM),
                )

                for _ in range(limit + 1):
                    response = self.search({"search": "acetone"})
                    self.assertEqual(response.status_code, status_code)
                response = self.search({"search": "acetone"})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(stub.requests), limit + 2)

    def test_auth_stage_plan_required_still_counts(self):
        self.ip = "198.51.100.130"
        limit = _limit()
        stub = self.stub_upstream(
            *[
                httpx.Response(403, json=_envelope("MCP_TRIAL_NOT_INCLUDED"))
                for _ in range(limit)
            ]
        )

        for _ in range(limit):
            self.search({"search": "acetone"})
        response = self.search({"search": "acetone"})

        self.assertEqual(response.status_code, 429)
        self.assertEqual(len(stub.requests), limit)


class MeSearchBalanceTest(SearchRouteTestCase):
    def test_balance_fields_are_camel_case(self):
        self.stub_upstream(
            httpx.Response(200, json={**base.ME_UPSTREAM, **BALANCE_UPSTREAM})
        )

        response = self.call("GET", "me")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {**base.ME_PUBLIC, **BALANCE_PUBLIC})

    def test_no_active_grant_is_null(self):
        upstream = {
            **base.ME_UPSTREAM,
            **BALANCE_UPSTREAM,
            "global_search_limit": 140,
            "global_search_remaining": 128,
            "global_search_staff_grant": None,
            "global_search_staff_grant_ends_on": None,
        }
        self.stub_upstream(httpx.Response(200, json=upstream))

        body = self.call("GET", "me").json()

        self.assertEqual(body["globalSearchLimit"], 140)
        self.assertEqual(body["globalSearchRemaining"], 128)
        self.assertIsNone(body["globalSearchStaffGrant"])
        self.assertIsNone(body["globalSearchStaffGrantEndsOn"])

    def test_older_upstream_without_the_fields_is_null_not_503(self):
        for upstream in (
            base.ME_UPSTREAM,
            {**base.ME_UPSTREAM, "global_search_limit": 500},
        ):
            with self.subTest(fields=sorted(upstream)):
                self.stub_upstream(httpx.Response(200, json=upstream))

                response = self.call("GET", "me")

                self.assertEqual(response.status_code, 200)
                body = response.json()
                for name in BALANCE_PUBLIC:
                    self.assertIn(name, body)
                expected_limit = upstream.get("global_search_limit")
                self.assertEqual(body["globalSearchLimit"], expected_limit)
                self.assertIsNone(body["globalSearchResetsAt"])


class SearchOpenAPITest(SearchRouteTestCase):
    def schema(self):
        return self.client.get("/openapi.json").json()

    def test_search_operation(self):
        operation = self.schema()["paths"][SEARCH_PATH]["get"]

        self.assertEqual(
            set(operation["responses"]),
            {"200", "400", "401", "403", "409", "429", "503"},
        )
        self.assertEqual(operation["tags"], ["INV MGR API"])
        self.assertEqual(operation["security"], [{"InvMgrApiKey": []}])
        params = {
            param["name"]: (param["required"], param["schema"]["type"])
            for param in operation["parameters"]
        }
        self.assertEqual(
            params,
            {
                "search": (True, "string"),
                "languageCode": (False, "string"),
                "region": (False, "string"),
                "minimumYear": (False, "integer"),
                "orderBy": (False, "string"),
            },
        )
        order_by = next(
            p for p in operation["parameters"] if p["name"] == "orderBy"
        )
        self.assertEqual(
            order_by["schema"]["enum"],
            ["revisionDate", "productName"],
        )
        description = operation["description"]
        for text in (
            "global_search:read",
            "POST /products/by-sds-id",
            "60",
            "GET /me",
            "409",
            "SEARCH_QUOTA_EXCEEDED",
            "resetsAt",
            "no hits counts",
            "GET /products?search=",
            "not counted",
        ):
            self.assertIn(text, description)
        conflict = operation["responses"]["409"]["content"]
        self.assertIn(
            "SEARCH_QUOTA_EXCEEDED",
            operation["responses"]["409"]["description"],
        )
        self.assertEqual(
            conflict["application/json"]["schema"],
            {"$ref": "#/components/schemas/InvMgrErrorSchema"},
        )

    def test_search_example_and_model(self):
        schema = self.schema()
        ok = schema["paths"][SEARCH_PATH]["get"]["responses"]["200"]
        content = ok["content"]["application/json"]

        example = content["example"]
        self.assertEqual(set(example), {"items"})
        for item in example["items"]:
            self.assertEqual(
                set(item), set(SEARCH_ITEMS_PUBLIC[0]) | {"sdsId"}
            )
        # A null field is part of the example.
        self.assertIsNone(example["items"][1]["productCode"])
        ref = content["schema"]["$ref"].rsplit("/", 1)[-1]
        self.assertEqual(
            set(schema["components"]["schemas"][ref]["properties"]),
            {"items"},
        )

    def test_me_documents_the_balance_fields_as_optional(self):
        schema = self.schema()
        operation = schema["paths"]["/inv-mgr/v1/me"]["get"]
        content = operation["responses"]["200"]["content"]["application/json"]
        ref = content["schema"]["$ref"].rsplit("/", 1)[-1]
        model = schema["components"]["schemas"][ref]

        for name in BALANCE_PUBLIC:
            with self.subTest(name=name):
                self.assertIn(name, model["properties"])
                self.assertNotIn(name, model.get("required", []))
                self.assertIn(name, content["example"])
