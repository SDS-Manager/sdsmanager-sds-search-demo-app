"""Contract tests of the INV MGR API reads of SDS requests and product
lists (DIMA-11408, slice 4a): GET /sds-requests, /sds-requests/{id},
/product-lists, /product-lists/{id}, /product-lists/{id}/items, and the
account fields on GET /me.

The upstream fixtures follow the plan section "sdsadmin responses (slice
4a)" and sdsadmin's inv_mgr_api/list_views.py, serializers.py and
views.py (`account_fields`). sdsadmin is an httpx MockTransport, as in
test_inv_mgr_routes.
"""

import copy

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base
from tests import test_inv_mgr_library_routes as library

import httpx  # noqa: E402

# isort: on

LEAK = base.LEAK
_envelope = base._envelope

USER_UPSTREAM = {"id": 77, "name": "Olga Owner"}
REQUEST_UPSTREAM = {
    "id": 9101,
    "product_name": "Acetone req",
    "supplier": "Acme",
    "product_code": "A-1",
    "external_system_id": "ERP-1",
    "language": "no",
    "location_id": 12,
    "status": "new",
    "created_by": USER_UPSTREAM,
    "created_at": "2026-01-01T08:00:00Z",
    "updated_at": "2026-01-01T08:00:00Z",
}
REQUEST_PUBLIC = {
    "id": 9101,
    "productName": "Acetone req",
    "supplier": "Acme",
    "productCode": "A-1",
    "externalSystemId": "ERP-1",
    "language": "no",
    "locationId": 12,
    "status": "new",
    "createdBy": {"id": 77, "name": "Olga Owner"},
    "createdAt": "2026-01-01T08:00:00Z",
    "updatedAt": "2026-01-01T08:00:00Z",
}
REQUEST_EMPTY_UPSTREAM = {
    "id": 9102,
    "product_name": None,
    "supplier": None,
    "product_code": None,
    "external_system_id": None,
    "language": None,
    "location_id": None,
    "status": None,
    "created_by": None,
    "created_at": None,
    "updated_at": None,
}
REQUEST_EMPTY_PUBLIC = {
    "id": 9102,
    "productName": None,
    "supplier": None,
    "productCode": None,
    "externalSystemId": None,
    "language": None,
    "locationId": None,
    "status": None,
    "createdBy": None,
    "createdAt": None,
    "updatedAt": None,
}
LIST_UPSTREAM = {
    "id": 501,
    "name": "import_2026.json",
    "status": "completed",
    "created_by": USER_UPSTREAM,
    "created_at": "2026-01-01T08:00:00Z",
    "row_count": 6,
    "product_count": 2,
    "open_request_count": 2,
}
LIST_PUBLIC = {
    "id": 501,
    "name": "import_2026.json",
    "status": "completed",
    "createdBy": {"id": 77, "name": "Olga Owner"},
    "createdAt": "2026-01-01T08:00:00Z",
    "rowCount": 6,
    "productCount": 2,
    "openRequestCount": 2,
    # Slice 4e: null for a list made in the app (sdsadmin sends null, or,
    # before slice 4e, nothing).
    "stoppedReason": None,
    "stoppedAtRow": None,
}
ROW_UPSTREAM = {
    "id": 9101,
    "state": "in_library",
    "product_name": "Acetone",
    "supplier": "Acme",
    "product_code": "A-1",
    "external_system_id": "ERP-1",
    "location_id": 12,
    "product_id": 9101,
    "sds_request_id": None,
}
ROW_PUBLIC = {
    "id": 9101,
    "state": "in_library",
    "productName": "Acetone",
    "supplier": "Acme",
    "productCode": "A-1",
    "externalSystemId": "ERP-1",
    "locationId": 12,
    "productId": 9101,
    "sdsRequestId": None,
}
OPEN_ROW_UPSTREAM = {
    **ROW_UPSTREAM,
    "id": 9102,
    "state": "open_request",
    "product_id": None,
    "sds_request_id": 9102,
}
OPEN_ROW_PUBLIC = {
    **ROW_PUBLIC,
    "id": 9102,
    "state": "open_request",
    "productId": None,
    "sdsRequestId": 9102,
}
# What a model serializer or a later sdsadmin might add: never published.
NOT_PUBLISHED = {
    "sds_id": 285382,
    "linked_sds_pdf_id": 285382,
    "wish_list_file": "/media/wish_lists/import_2026.json",
    "download_link": "files/tok/",
    "created_by_email": "olga@example.test",
    "proposed_sds_pdf": 391204,
}
USER_NOT_PUBLISHED = {"email": "olga@example.test", "avatar": "/media/a.png"}


def _page(*items, total=None, has_more=False, next_cursor=None):
    return {
        "items": list(items),
        "total_count": len(items) if total is None else total,
        "has_more": has_more,
        "next_cursor": next_cursor,
    }


def _public_page(*items, total=None, has_more=False, next_cursor=None):
    return {
        "items": list(items),
        "totalCount": len(items) if total is None else total,
        "hasMore": has_more,
        "nextCursor": next_cursor,
    }


def _with_extras(item):
    """The item with fields the public schema does not list, also on
    its user."""
    extra = {**copy.deepcopy(item), **NOT_PUBLISHED}
    if extra.get("created_by"):
        extra["created_by"] = {**extra["created_by"], **USER_NOT_PUBLISHED}
    return extra


# Public path -> (upstream path, a 200 upstream body, its public body).
ROUTES = {
    "sds-requests": (
        "sds-requests/",
        _page(REQUEST_UPSTREAM),
        _public_page(REQUEST_PUBLIC),
    ),
    "sds-requests/9101": (
        "sds-requests/9101/",
        REQUEST_UPSTREAM,
        REQUEST_PUBLIC,
    ),
    "product-lists": (
        "product-lists/",
        _page(LIST_UPSTREAM),
        _public_page(LIST_PUBLIC),
    ),
    "product-lists/501": (
        "product-lists/501/",
        LIST_UPSTREAM,
        LIST_PUBLIC,
    ),
    "product-lists/501/items": (
        "product-lists/501/items/",
        _page(ROW_UPSTREAM),
        _public_page(ROW_PUBLIC),
    ),
}
ID_ROUTES = (
    "sds-requests/{}",
    "product-lists/{}",
    "product-lists/{}/items",
)
OPERATIONS = {
    "/inv-mgr/v1/sds-requests": "sds-requests",
    "/inv-mgr/v1/sds-requests/{id}": "sds-requests/9101",
    "/inv-mgr/v1/product-lists": "product-lists",
    "/inv-mgr/v1/product-lists/{id}": "product-lists/501",
    "/inv-mgr/v1/product-lists/{id}/items": "product-lists/501/items",
}

ACCOUNT_UPSTREAM = {
    "permissions": ["add_substance", "edit_sds", "import_product_list"],
    "plan_name": "pro",
    "is_trial": False,
    "plan_sds_limit": 1000,
    "sds_count": 412,
    "plan_sds_remaining": 588,
    "sds_request_count": 7,
    "add_limit": 100,
    "add_used": 100,
    "add_remaining": 0,
    "add_resets_at": "2026-12-20T10:00:00Z",
    "add_window_days": 30,
}
ACCOUNT_PUBLIC = {
    "permissions": ["add_substance", "edit_sds", "import_product_list"],
    "planName": "pro",
    "isTrial": False,
    "planSdsLimit": 1000,
    "sdsCount": 412,
    "planSdsRemaining": 588,
    "sdsRequestCount": 7,
    "addLimit": 100,
    "addUsed": 100,
    "addRemaining": 0,
    "addResetsAt": "2026-12-20T10:00:00Z",
    "addWindowDays": 30,
}


class ListRouteTestCase(library.LibraryRouteTestCase):
    def get(self, path, params=None, headers=None):
        return self.call("GET", path, params=params, headers=headers)


class ForwardingTest(ListRouteTestCase):
    def test_sds_requests_every_parameter_is_renamed(self):
        stub = self.stub_upstream(
            httpx.Response(200, json=_page(REQUEST_UPSTREAM))
        )

        with self.with_secret():
            response = self.get(
                "sds-requests",
                {
                    "locationId": "12",
                    "status": "new",
                    "updatedAfter": "2026-01-01",
                    "cursor": "c1",
                    "limit": "50",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(stub.requests), 1)
        self.assert_upstream(
            stub.requests[0],
            "GET",
            "sds-requests/",
            {
                "location_id": "12",
                "status": "new",
                "updated_after": "2026-01-01",
                "cursor": "c1",
                "limit": "50",
            },
        )

    def test_values_are_forwarded_as_sent(self):
        stub = self.stub_upstream(
            httpx.Response(200, json=_page()),
            httpx.Response(200, json=_page()),
        )

        with self.with_secret():
            self.get("sds-requests", {"status": "", "limit": "500"})
            self.get("sds-requests", {"status": "SomethingNew"})

        self.assertEqual(
            dict(stub.requests[0].url.params), {"status": "", "limit": "500"}
        )
        self.assertEqual(
            dict(stub.requests[1].url.params), {"status": "SomethingNew"}
        )

    def test_paging_only_routes_forward_cursor_and_limit(self):
        for path in ("product-lists", "product-lists/501/items"):
            with self.subTest(path=path):
                upstream_path, upstream, _ = ROUTES[path]
                stub = self.stub_upstream(httpx.Response(200, json=upstream))

                with self.with_secret():
                    response = self.get(path, {"cursor": "c2", "limit": "2"})

                self.assertEqual(response.status_code, 200)
                self.assert_upstream(
                    stub.requests[0],
                    "GET",
                    upstream_path,
                    {"cursor": "c2", "limit": "2"},
                )

    def test_unknown_parameters_are_400_without_upstream_call(self):
        unknown = {
            **library.NON_CONTRACT_PARAMS,
            "search": "acetone",
            "wish_list_id": "501",
            "status_in": "new",
        }
        for path in ROUTES:
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.get(path, unknown)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json()["details"],
                    {"field": library.FIRST_NON_CONTRACT_PARAM},
                )
                self.assertEqual(stub.requests, [])

    def test_detail_routes_take_no_parameter(self):
        for path in ("sds-requests/9101", "product-lists/501"):
            for name in ("cursor", "limit"):
                with self.subTest(path=path, name=name):
                    stub = self.stub_upstream()

                    response = self.get(path, {name: "5"})

                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        response.json()["details"], {"field": name}
                    )
                    self.assertEqual(stub.requests, [])

    def test_only_the_integer_goes_into_the_path(self):
        for public, upstream_path in (
            ("sds-requests/0042", "sds-requests/42/"),
            ("product-lists/0042", "product-lists/42/"),
            ("product-lists/0042/items", "product-lists/42/items/"),
        ):
            with self.subTest(path=public):
                body = REQUEST_UPSTREAM if "sds" in public else LIST_UPSTREAM
                if public.endswith("items"):
                    body = _page()
                stub = self.stub_upstream(httpx.Response(200, json=body))

                with self.with_secret():
                    self.get(public)

                self.assert_upstream(stub.requests[0], "GET", upstream_path)

    def test_trailing_slash_is_served_not_redirected(self):
        stub = self.stub_upstream(
            httpx.Response(200, json=_page(LIST_UPSTREAM))
        )

        response = self.get("product-lists/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(stub.requests[0].url.path.count("//"), 0)


class ResponseShapeTest(ListRouteTestCase):
    def test_each_route_answers_the_exact_public_body(self):
        for path, (_, upstream, public) in ROUTES.items():
            with self.subTest(path=path):
                self.stub_upstream(httpx.Response(200, json=upstream))

                response = self.get(path)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), public)

    def test_fields_not_in_the_schema_are_dropped(self):
        for path, upstream, public in (
            (
                "sds-requests",
                _page(_with_extras(REQUEST_UPSTREAM)),
                _public_page(REQUEST_PUBLIC),
            ),
            (
                "sds-requests/9101",
                _with_extras(REQUEST_UPSTREAM),
                REQUEST_PUBLIC,
            ),
            (
                "product-lists",
                _page(_with_extras(LIST_UPSTREAM)),
                _public_page(LIST_PUBLIC),
            ),
            (
                "product-lists/501",
                _with_extras(LIST_UPSTREAM),
                LIST_PUBLIC,
            ),
            (
                "product-lists/501/items",
                _page(_with_extras(ROW_UPSTREAM)),
                _public_page(ROW_PUBLIC),
            ),
        ):
            with self.subTest(path=path):
                self.stub_upstream(httpx.Response(200, json=upstream))

                response = self.get(path)

                self.assertEqual(response.json(), public)
                for text in ("285382", "391204", "/media/", "@", "files/"):
                    self.assertNotIn(text, response.text)

    def test_envelope_paging_fields_pass(self):
        self.stub_upstream(
            httpx.Response(
                200,
                json=_page(
                    ROW_UPSTREAM,
                    OPEN_ROW_UPSTREAM,
                    total=6,
                    has_more=True,
                    next_cursor="eyJrIjo5MTAyfQ:1tX:Ab",
                ),
            )
        )

        response = self.get("product-lists/501/items", {"limit": "2"})

        self.assertEqual(
            response.json(),
            _public_page(
                ROW_PUBLIC,
                OPEN_ROW_PUBLIC,
                total=6,
                has_more=True,
                next_cursor="eyJrIjo5MTAyfQ:1tX:Ab",
            ),
        )

    def test_nulls_stay_null(self):
        self.stub_upstream(
            httpx.Response(200, json=_page(REQUEST_EMPTY_UPSTREAM)),
            httpx.Response(
                200,
                json={**LIST_UPSTREAM, "name": None, "created_by": None},
            ),
            httpx.Response(
                200,
                json={
                    **LIST_UPSTREAM,
                    "created_by": {"id": 78, "name": None},
                },
            ),
        )

        requests = self.get("sds-requests").json()
        no_creator = self.get("product-lists/501").json()
        no_name = self.get("product-lists/501").json()

        self.assertEqual(requests, _public_page(REQUEST_EMPTY_PUBLIC))
        self.assertEqual(
            no_creator, {**LIST_PUBLIC, "name": None, "createdBy": None}
        )
        self.assertEqual(no_name["createdBy"], {"id": 78, "name": None})

    def test_unknown_enumerated_values_pass_through(self):
        self.stub_upstream(
            httpx.Response(
                200,
                json=_page({**REQUEST_UPSTREAM, "status": "brand_new_state"}),
            ),
            httpx.Response(200, json={**LIST_UPSTREAM, "status": "queued"}),
            httpx.Response(
                200, json=_page({**ROW_UPSTREAM, "state": "merged"})
            ),
        )

        request = self.get("sds-requests")
        product_list = self.get("product-lists/501")
        rows = self.get("product-lists/501/items")

        self.assertEqual(request.status_code, 200)
        self.assertEqual(
            request.json()["items"][0]["status"], "brand_new_state"
        )
        self.assertEqual(product_list.status_code, 200)
        self.assertEqual(product_list.json()["status"], "queued")
        self.assertEqual(rows.status_code, 200)
        self.assertEqual(rows.json()["items"][0]["state"], "merged")

    def test_every_known_state_passes(self):
        for state in ("in_library", "archived", "open_request", "pending"):
            with self.subTest(state=state):
                self.stub_upstream(
                    httpx.Response(
                        200, json=_page({**ROW_UPSTREAM, "state": state})
                    )
                )

                body = self.get("product-lists/501/items").json()

                self.assertEqual(body["items"][0]["state"], state)

    def test_a_broken_upstream_body_is_503_without_text(self):
        self.stub_upstream(
            httpx.Response(200, json=_page({"id": "x", "state": LEAK}))
        )

        response = self.get("product-lists/501/items")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(), {"message": "UNAVAILABLE", "details": {}}
        )
        self.assertNotIn(LEAK, response.text)


class PathIdTest(ListRouteTestCase):
    def test_non_integer_id_is_404_without_upstream_call(self):
        for template in ID_ROUTES:
            for raw in ("abc", "1.5", "-1", "1e3", "%20", "9" * 20):
                path = template.format(raw)
                with self.subTest(path=path):
                    stub = self.stub_upstream()

                    response = self.get(path)

                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(
                        response.json(),
                        {"message": "ID_NOT_FOUND", "details": {}},
                    )
                    self.assertEqual(stub.requests, [])

    def test_key_is_checked_before_the_id(self):
        for template in ID_ROUTES:
            path = template.format("abc")
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.client.get(
                    f"/inv-mgr/v1/{path}", headers={"X-Real-IP": self.ip}
                )

                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["message"], "KEY_MISSING")
                self.assertEqual(stub.requests, [])

    def test_id_too_long_for_upstream_is_its_plain_404(self):
        # 19 digits pass here; sdsadmin's pattern stops at 18 and Django
        # answers its own 404 (an HTML page, or DEFAULT_NOT_FOUND).
        long_id = "9" * 19
        for template in ID_ROUTES:
            for answer in (
                httpx.Response(404, text="<h1>Not Found</h1>" + LEAK),
                httpx.Response(404, json=_envelope("DEFAULT_NOT_FOUND")),
            ):
                path = template.format(long_id)
                with self.subTest(path=path, body=answer.text[:20]):
                    stub = self.stub_upstream(answer)

                    response = self.get(path)

                    self.assertEqual(len(stub.requests), 1)
                    self.assertIn(long_id, stub.requests[0].url.path)
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(
                        response.json(),
                        {"message": "ID_NOT_FOUND", "details": {}},
                    )
                    self.assertNotIn(LEAK, response.text)


class ErrorTest(ListRouteTestCase):
    def error(self, path, status_code, body, headers=None, params=None):
        self.stub_upstream(
            httpx.Response(status_code, json=body, headers=headers)
        )
        response = self.get(path, params)
        self.assertNotIn(LEAK, response.text)
        return response

    def assert_every_route(self, status_code, body, expected, headers=None):
        for path in ROUTES:
            with self.subTest(path=path):
                response = self.error(path, status_code, body, headers)

                self.assertEqual(response.status_code, expected[0])
                self.assertEqual(response.json(), expected[1])
                yield response

    def test_not_found_names_the_ids(self):
        for path, params, ids in (
            ("sds-requests", {"locationId": "12"}, [12]),
            ("sds-requests/9101", None, [9101]),
            ("product-lists/501", None, [501]),
            ("product-lists/501/items", None, [501]),
        ):
            with self.subTest(path=path):
                response = self.error(
                    path,
                    404,
                    _envelope("INV_MGR_API_NOT_FOUND", ids=ids),
                    params=params,
                )

                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.json(),
                    {"message": "ID_NOT_FOUND", "details": {"ids": ids}},
                )

    def test_not_found_names_only_the_ids_sent(self):
        # As the slice 4c lists: an id the client did not send (as the
        # path id or `locationId`) is never named; nothing left is `{}`.
        for path, params, upstream_ids, public in (
            ("sds-requests", {"locationId": "0012"}, [12], [12]),
            ("sds-requests", {"locationId": "12"}, [12, 391204], [12]),
            ("sds-requests", None, [12], None),
            ("sds-requests", {"locationId": "12"}, ["12"], None),
            ("sds-requests/9101", None, [9101, 77], [9101]),
            ("sds-requests/9101", None, [391204], None),
            ("product-lists", None, [501], None),
            ("product-lists/501", None, [501, 12], [501]),
            ("product-lists/501", None, [12], None),
            ("product-lists/501/items", None, [501, 391204], [501]),
            ("product-lists/501/items", None, [True], None),
        ):
            with self.subTest(path=path, params=params, ids=upstream_ids):
                response = self.error(
                    path,
                    404,
                    _envelope("INV_MGR_API_NOT_FOUND", ids=upstream_ids),
                    params=params,
                )

                self.assertEqual(response.status_code, 404)
                details = {"ids": public} if public else {}
                self.assertEqual(
                    response.json(),
                    {"message": "ID_NOT_FOUND", "details": details},
                )
                self.assertNotIn("391204", response.text)

    def test_invalid_request_field_is_camel_case(self):
        for path, field, public in (
            ("sds-requests", "location_id", "locationId"),
            ("sds-requests", "updated_after", "updatedAfter"),
            ("sds-requests", "status", "status"),
            ("sds-requests", "wish_list_id", "wishListId"),
            ("product-lists", "cursor", "cursor"),
            ("product-lists/501/items", "cursor", "cursor"),
            ("sds-requests/9101", "page", "page"),
        ):
            with self.subTest(path=path, field=field):
                response = self.error(
                    path,
                    400,
                    _envelope("INV_MGR_API_INVALID_REQUEST", field=field),
                )

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": public},
                    },
                )

    def test_limit_too_high(self):
        list(
            self.assert_every_route(
                400,
                _envelope(
                    "INV_MGR_API_LIMIT_TOO_HIGH", field="limit", max=200
                ),
                (
                    400,
                    {
                        "message": "LIMIT_TOO_HIGH",
                        "details": {"field": "limit", "max": 200},
                    },
                ),
            )
        )

    def test_missing_import_right_is_403_forbidden(self):
        for path in (
            "product-lists",
            "product-lists/501",
            "product-lists/501/items",
        ):
            with self.subTest(path=path):
                response = self.error(
                    path, 403, _envelope("DEFAULT_NOT_PERMISSION")
                )

                self.assertEqual(response.status_code, 403)
                self.assertEqual(
                    response.json(), {"message": "FORBIDDEN", "details": {}}
                )

    def test_scope_required(self):
        list(
            self.assert_every_route(
                403,
                _envelope(
                    "INV_MGR_API_SCOPE_REQUIRED",
                    required_scope="product_list:read",
                ),
                (
                    403,
                    {
                        "message": "SCOPE_REQUIRED",
                        "details": {"requiredScope": "product_list:read"},
                    },
                ),
            )
        )

    def test_trial_without_the_api_is_plan_required(self):
        self.ip = "198.51.100.140"
        response = self.error(
            "product-lists", 403, _envelope("MCP_TRIAL_NOT_INCLUDED")
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.json(), {"message": "PLAN_REQUIRED", "details": {}}
        )

    def test_rate_limited_passes_retry_after(self):
        for response in self.assert_every_route(
            429,
            _envelope("INV_MGR_API_RATE_LIMITED", limit="key_minute"),
            (
                429,
                {
                    "message": "RATE_LIMITED",
                    "details": {"limit": "key_minute"},
                },
            ),
            headers={"Retry-After": "7"},
        ):
            self.assertEqual(response.headers.get("Retry-After"), "7")

    def test_database_budget_504_is_503_unavailable(self):
        for response in self.assert_every_route(
            504,
            _envelope("DATABASE_UNAVAILABLE"),
            (503, {"message": "UNAVAILABLE", "details": {}}),
            headers={"Retry-After": "3"},
        ):
            self.assertEqual(response.headers.get("Retry-After"), "3")

    def test_upstream_405_never_leaks(self):
        # The gateway only sends GET; a 405 would be an edge fault.
        for response in self.assert_every_route(
            405,
            {"detail": LEAK},
            (405, {"message": "INVALID_REQUEST", "details": {}}),
        ):
            self.assertNotIn("detail", response.json())

    def test_other_method_at_the_gateway_is_405_in_the_envelope(self):
        for path in ROUTES:
            with self.subTest(path=path):
                stub = self.stub_upstream()

                # DELETE: `POST /sds-requests` is the create (slice 4b).
                response = self.call("DELETE", path)

                self.assertEqual(response.status_code, 405)
                self.assertEqual(set(response.json()), {"message", "details"})
                self.assertEqual(stub.requests, [])


class MeAccountFieldsTest(ListRouteTestCase):
    def test_account_fields_are_camel_case(self):
        self.stub_upstream(
            httpx.Response(200, json={**base.ME_UPSTREAM, **ACCOUNT_UPSTREAM})
        )

        response = self.call("GET", "me")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {**base.ME_PUBLIC, **ACCOUNT_PUBLIC})

    def test_unlimited_plan_and_free_slot_are_null(self):
        upstream = {
            **base.ME_UPSTREAM,
            **ACCOUNT_UPSTREAM,
            "plan_name": None,
            "is_trial": True,
            "plan_sds_limit": None,
            "plan_sds_remaining": None,
            "add_used": 3,
            "add_remaining": 97,
            "add_resets_at": None,
            "permissions": [],
        }
        self.stub_upstream(httpx.Response(200, json=upstream))

        body = self.call("GET", "me").json()

        self.assertIsNone(body["planName"])
        self.assertTrue(body["isTrial"])
        self.assertIsNone(body["planSdsLimit"])
        self.assertIsNone(body["planSdsRemaining"])
        self.assertIsNone(body["addResetsAt"])
        self.assertEqual(body["addRemaining"], 97)
        self.assertEqual(body["permissions"], [])

    def test_older_upstream_without_the_fields_is_null_not_503(self):
        for upstream in (
            base.ME_UPSTREAM,
            {**base.ME_UPSTREAM, "add_limit": 100},
        ):
            with self.subTest(fields=sorted(upstream)):
                self.stub_upstream(httpx.Response(200, json=upstream))

                response = self.call("GET", "me")

                self.assertEqual(response.status_code, 200)
                body = response.json()
                for name in ACCOUNT_PUBLIC:
                    self.assertIn(name, body)
                self.assertEqual(body["addLimit"], upstream.get("add_limit"))
                self.assertIsNone(body["permissions"])
                self.assertIsNone(body["addWindowDays"])


class ListOpenAPITest(ListRouteTestCase):
    def schema(self):
        return self.client.get("/openapi.json").json()

    def test_operations_codes_and_descriptions(self):
        paths = self.schema()["paths"]

        for path in OPERATIONS:
            with self.subTest(path=path):
                # `POST /sds-requests` is the create (slice 4b).
                self.assertIn("get", paths[path])
                operation = paths[path]["get"]
                codes = {"200", "400", "401", "403", "429", "503"}
                if path != "/inv-mgr/v1/product-lists":
                    codes.add("404")
                self.assertEqual(set(operation["responses"]), codes)
                self.assertEqual(operation["tags"], ["INV MGR API"])
                self.assertEqual(operation["security"], [{"InvMgrApiKey": []}])
                description = operation["description"]
                self.assertIn("product_list:read", description)
                if "product-lists" in path:
                    self.assertIn("import product list", description)
                    self.assertIn("not counted", description)
                else:
                    self.assertIn("has no SDS yet", description)
                if path.endswith("/items"):
                    for text in (
                        "POST /products/sds",
                        "GET /sds-requests/{id}",
                    ):
                        self.assertIn(text, description)
                if "{id}" not in path or path.endswith("/items"):
                    self.assertIn("nextCursor", description)

    def test_parameters(self):
        paths = self.schema()["paths"]

        def params(path):
            return {
                param["name"]: (param["in"], param["schema"]["type"])
                for param in paths[path]["get"].get("parameters", [])
            }

        self.assertEqual(
            params("/inv-mgr/v1/sds-requests"),
            {
                "locationId": ("query", "integer"),
                "status": ("query", "string"),
                "updatedAfter": ("query", "string"),
                "cursor": ("query", "string"),
                "limit": ("query", "integer"),
            },
        )
        self.assertEqual(
            params("/inv-mgr/v1/sds-requests/{id}"),
            {"id": ("path", "integer")},
        )
        self.assertEqual(
            params("/inv-mgr/v1/product-lists"),
            {"cursor": ("query", "string"), "limit": ("query", "integer")},
        )
        self.assertEqual(
            params("/inv-mgr/v1/product-lists/{id}"),
            {"id": ("path", "integer")},
        )
        self.assertEqual(
            params("/inv-mgr/v1/product-lists/{id}/items"),
            {
                "id": ("path", "integer"),
                "cursor": ("query", "string"),
                "limit": ("query", "integer"),
            },
        )

    def test_examples_match_the_public_shapes(self):
        schema = self.schema()
        components = schema["components"]["schemas"]

        for path, route in OPERATIONS.items():
            with self.subTest(path=path):
                content = schema["paths"][path]["get"]["responses"]["200"][
                    "content"
                ]["application/json"]
                example = content["example"]
                public = ROUTES[route][2]
                if "items" in public:
                    self.assertEqual(set(example), set(public))
                    for item in example["items"]:
                        self.assertEqual(set(item), set(public["items"][0]))
                else:
                    self.assertEqual(set(example), set(public))
                ref = content["schema"]["$ref"].rsplit("/", 1)[-1]
                self.assertIn(ref, components)

    def test_enumerated_values_are_open_strings(self):
        components = self.schema()["components"]["schemas"]

        for model, name in (
            ("SdsRequestSchema", "status"),
            ("ProductListSchema", "status"),
            ("ProductListRowSchema", "state"),
        ):
            with self.subTest(model=model):
                prop = components[model]["properties"][name]
                self.assertEqual(prop["type"], "string")
                self.assertNotIn("enum", prop)
                self.assertNotIn("$ref", prop)
                self.assertIn("Known values", prop["description"])
        user = components["UserRefSchema"]["properties"]
        self.assertEqual(set(user), {"id", "name"})

    def test_me_documents_the_account_fields_as_optional(self):
        schema = self.schema()
        operation = schema["paths"]["/inv-mgr/v1/me"]["get"]
        content = operation["responses"]["200"]["content"]["application/json"]
        ref = content["schema"]["$ref"].rsplit("/", 1)[-1]
        model = schema["components"]["schemas"][ref]

        for name in ACCOUNT_PUBLIC:
            with self.subTest(name=name):
                self.assertIn(name, model["properties"])
                self.assertNotIn(name, model.get("required", []))
                self.assertIn(name, content["example"])
        self.assertIsNone(content["example"]["addResetsAt"])
