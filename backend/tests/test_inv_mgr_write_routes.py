"""Contract tests of the INV MGR API write routes (DIMA-11408, slice 3a):
POST /locations, PATCH /locations/{id}, PATCH /products/{id} and
POST /products/{id}/move|copy|archive|restore.

Upstream requests, answers and error codes are those of the plan section
"sdsadmin responses (slice 3a)". sdsadmin is an httpx MockTransport, as
in test_inv_mgr_routes.
"""

import copy
import json
from unittest import mock

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base
from tests import test_inv_mgr_library_routes as library

import httpx  # noqa: E402

from app.core.config import settings  # noqa: E402

# isort: on

API_KEY = base.API_KEY
LEAK = base.LEAK
_envelope = base._envelope
_sds_id = library._sds_id

LOCATION_UPSTREAM = copy.deepcopy(library.LOCATIONS_UPSTREAM["items"][0])
LOCATION_PUBLIC = copy.deepcopy(library.LOCATIONS_PUBLIC["items"][0])
PRODUCT_UPSTREAM = copy.deepcopy(library.PRODUCTS_UPSTREAM["items"][0])
# Without the two SDS ids, which are tokens checked separately.
PRODUCT_PUBLIC = copy.deepcopy(library.PRODUCT_ITEM_PUBLIC)

# (public method, public path, public body, upstream method, upstream
# path, upstream body, upstream status, answer kind)
ROUTES = (
    (
        "POST",
        "locations",
        {"name": "Room 2", "parentId": 7},
        "POST",
        "locations/",
        {"name": "Room 2", "parent_id": 7},
        201,
        "location",
    ),
    (
        "PATCH",
        "locations/12",
        {"name": "Room 2B", "description": "", "parentId": 3},
        "PATCH",
        "locations/12/",
        {"name": "Room 2B", "description": "", "parent_id": 3},
        200,
        "location",
    ),
    (
        "PATCH",
        "products/5501",
        {
            "productName": "Acetone 99%",
            "chemicalNameSynonyms": "Dimethyl ketone",
            "sku": "SKU-1",
            "externalSystemId": "",
            "externalSystemUrl": "https://erp.example.test/items/9",
        },
        "PATCH",
        "products/5501/",
        {
            "product_name": "Acetone 99%",
            "chemical_name_synonyms": "Dimethyl ketone",
            "sku": "SKU-1",
            "external_system_id": "",
            "external_system_url": "https://erp.example.test/items/9",
        },
        200,
        "product",
    ),
    (
        "POST",
        "products/5501/move",
        {"locationId": 14},
        "POST",
        "products/5501/move/",
        {"location_id": 14},
        200,
        "product",
    ),
    (
        "POST",
        "products/5501/copy",
        {"locationId": 14},
        "POST",
        "products/5501/copy/",
        {"location_id": 14},
        201,
        "product",
    ),
    (
        "POST",
        "products/5501/archive",
        None,
        "POST",
        "products/5501/archive/",
        None,
        200,
        "product",
    ),
    (
        "POST",
        "products/5501/restore",
        None,
        "POST",
        "products/5501/restore/",
        None,
        200,
        "product",
    ),
)
# One valid call per route: (method, path, json).
CALLS = tuple((route[0], route[1], route[2]) for route in ROUTES)
PRODUCT_ID_PATHS = (
    "products/{}",
    "products/{}/move",
    "products/{}/copy",
    "products/{}/archive",
    "products/{}/restore",
)


def _sent(request):
    """The JSON body of an upstream request, or None when it has none."""
    return json.loads(request.content) if request.content else None


class WriteRouteTestCase(library.LibraryRouteTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(
            settings, "SDS_GATEWAY_SECRET", base.GATEWAY_SECRET
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, kind, status_code=200):
        body = LOCATION_UPSTREAM if kind == "location" else PRODUCT_UPSTREAM
        return httpx.Response(status_code, json=body)

    def assert_refused(self, response, stub, status_code, details):
        self.assertEqual(response.status_code, status_code)
        message = "ID_NOT_FOUND" if status_code == 404 else "INVALID_REQUEST"
        self.assertEqual(
            response.json(), {"message": message, "details": details}
        )
        self.assertEqual(stub.requests, [])


class EachRouteTest(WriteRouteTestCase):
    def test_upstream_call_and_public_answer(self):
        for (
            method,
            path,
            body,
            up_method,
            up_path,
            up_body,
            up_status,
            kind,
        ) in ROUTES:
            with self.subTest(route=f"{method} {path}"):
                stub = self.stub_upstream(self.answer(kind, up_status))

                response = self.call(method, path, json=body)

                self.assertEqual(response.status_code, up_status)
                self.assertEqual(len(stub.requests), 1)
                upstream = stub.requests[0]
                self.assert_upstream(upstream, up_method, up_path)
                self.assertEqual(_sent(upstream), up_body)
                if up_body is None:
                    self.assertNotIn("Content-Type", upstream.headers)
                else:
                    self.assertEqual(
                        upstream.headers["Content-Type"], "application/json"
                    )
                answer = response.json()
                if kind == "location":
                    self.assertEqual(answer, LOCATION_PUBLIC)
                    continue
                sds_id = answer.pop("sdsId")
                newer_sds_id = answer.pop("newerSdsId")
                self.assertEqual(answer, PRODUCT_PUBLIC)
                self.assertNotIn("285382", sds_id)
                self.assertEqual(_sds_id(sds_id), 285382)
                self.assertEqual(_sds_id(newer_sds_id), 391204)

    def test_undocumented_success_status_is_503(self):
        # Second review, L3: only the route's documented success status
        # passes; any other 2xx is 503 UNAVAILABLE, logged without the
        # body.
        for method, path, body, kind, up_status in (
            ("POST", "locations", {"name": "A"}, "location", 200),
            ("POST", "products/5501/copy", {"locationId": 1}, "product", 200),
            ("POST", "products/5501/move", {"locationId": 1}, "product", 201),
            ("PATCH", "products/5501", {"sku": "A"}, "product", 202),
            ("POST", "products/5501/archive", None, "product", 204),
        ):
            with self.subTest(path=path, status=up_status):
                self.stub_upstream(self.answer(kind, up_status))

                with self.assertLogs(
                    "app.clients.inv_mgr_api_client", "ERROR"
                ) as logs:
                    response = self.call(method, path, json=body)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json(), {"message": "UNAVAILABLE", "details": {}}
                )
                self.assertNotIn("Acetone", " ".join(logs.output))

    def test_archive_and_restore_take_no_body_or_an_empty_object(self):
        for path in ("products/5501/archive", "products/5501/restore"):
            for kwargs in (
                {},
                {"json": {}},
                {
                    "content": b"  ",
                    "headers": {"Content-Type": "application/json"},
                },
            ):
                with self.subTest(path=path, kwargs=kwargs):
                    stub = self.stub_upstream(self.answer("product"))

                    response = self.call("POST", path, **kwargs)

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(stub.requests[0].content, b"")

    def test_create_without_parent_sends_no_parent(self):
        stub = self.stub_upstream(self.answer("location", 201))

        self.call("POST", "locations", json={"name": "Root"})

        self.assertEqual(_sent(stub.requests[0]), {"name": "Root"})

    def test_create_with_null_parent_sends_null(self):
        stub = self.stub_upstream(self.answer("location", 201))

        self.call("POST", "locations", json={"name": "R", "parentId": None})

        self.assertEqual(
            _sent(stub.requests[0]), {"name": "R", "parent_id": None}
        )

    def test_trailing_slash_on_a_write_is_served_not_redirected(self):
        stub = self.stub_upstream(self.answer("product"))

        response = self.client.post(
            "/inv-mgr/v1/products/5501/move/",
            json={"locationId": 14},
            headers={"X-Real-IP": self.ip, **library.KEY_HEADER},
            follow_redirects=False,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(stub.requests[0].url.path.count("move"), 1)


class PatchAbsentVersusNullTest(WriteRouteTestCase):
    def test_location_parent_null_is_sent_and_absent_is_not(self):
        for body, forwarded in (
            ({"parentId": None}, {"parent_id": None}),
            ({"name": "Room 2B"}, {"name": "Room 2B"}),
            ({"description": ""}, {"description": ""}),
            (
                {"name": "Room 2B", "parentId": None},
                {"name": "Room 2B", "parent_id": None},
            ),
        ):
            with self.subTest(body=body):
                stub = self.stub_upstream(self.answer("location"))

                self.call("PATCH", "locations/12", json=body)

                self.assertEqual(_sent(stub.requests[0]), forwarded)

    def test_product_fields_sent_are_the_only_ones_forwarded(self):
        for body, forwarded in (
            ({"sku": ""}, {"sku": ""}),
            ({"externalSystemId": None}, {"external_system_id": None}),
            (
                {"productName": "X", "externalSystemUrl": ""},
                {"product_name": "X", "external_system_url": ""},
            ),
        ):
            with self.subTest(body=body):
                stub = self.stub_upstream(self.answer("product"))

                self.call("PATCH", "products/5501", json=body)

                self.assertEqual(_sent(stub.requests[0]), forwarded)

    def test_empty_patch_is_left_to_upstream(self):
        for path in ("locations/12", "products/5501"):
            with self.subTest(path=path):
                stub = self.stub_upstream(
                    httpx.Response(
                        400,
                        json=_envelope(
                            "INV_MGR_API_INVALID_REQUEST", field="body"
                        ),
                    )
                )

                response = self.call("PATCH", path, json={})

                self.assertEqual(_sent(stub.requests[0]), {})
                self.assertEqual(
                    response.json(),
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": "body"},
                    },
                )


class StrictBodyTest(WriteRouteTestCase):
    def test_unknown_fields_are_400_naming_the_field(self):
        for method, path, body, field in (
            ("POST", "locations", {"name": "A", "colour": "red"}, "colour"),
            # The upstream name is not a public one.
            ("POST", "locations", {"name": "A", "parent_id": 7}, "parent_id"),
            (
                "PATCH",
                "locations/12",
                {"responsibleUsers": []},
                "responsibleUsers",
            ),
            # First alphabetically, as sdsadmin answers.
            ("PATCH", "products/5501", {"zeta": 1, "alpha": 2}, "alpha"),
            ("PATCH", "products/5501", {"product_name": "X"}, "product_name"),
            ("POST", "products/5501/move", {"locationId": 1, "x": 1}, "x"),
            ("POST", "products/5501/copy", {"location_id": 1}, "location_id"),
            ("POST", "products/5501/archive", {"reason": "old"}, "reason"),
            ("POST", "products/5501/restore", {"force": True}, "force"),
        ):
            with self.subTest(path=path, body=body):
                stub = self.stub_upstream()

                response = self.call(method, path, json=body)

                self.assert_refused(response, stub, 400, {"field": field})

    def test_ean_and_upc_are_forwarded_for_upstream_to_decide(self):
        # Decision 1: writable on the company's own private SDS only;
        # sdsadmin knows which SDS that is, so the gateway forwards them.
        for body, upstream_body in (
            ({"ean": "7340165034308"}, {"ean": "7340165034308"}),
            ({"upc": "0123"}, {"upc": "0123"}),
            ({"sku": "S", "upc": ""}, {"sku": "S", "upc": ""}),
            ({"ean": None}, {"ean": None}),
        ):
            with self.subTest(body=body):
                stub = self.stub_upstream(self.answer("product"))

                response = self.call("PATCH", "products/5501", json=body)

                self.assertEqual(response.status_code, 200)
                (upstream,) = stub.requests
                self.assert_upstream(upstream, "PATCH", "products/5501/")
                self.assertEqual(_sent(upstream), upstream_body)

    def test_ean_and_upc_keep_the_strict_body_rules(self):
        for body, field in (
            ({"ean": 7340165034308}, "ean"),
            ({"upc": ["0123"]}, "upc"),
            # An unknown field first, as sdsadmin checks.
            ({"aaa": 1, "ean": "1"}, "aaa"),
            ({"ean_code": "1"}, "ean_code"),
        ):
            with self.subTest(body=body):
                stub = self.stub_upstream()

                response = self.call("PATCH", "products/5501", json=body)

                self.assert_refused(response, stub, 400, {"field": field})

    def test_shared_sds_refusal_is_mapped_with_its_reason(self):
        for field in ("ean", "upc"):
            with self.subTest(field=field):
                self.stub_upstream(
                    httpx.Response(
                        400,
                        json=_envelope(
                            "INV_MGR_API_INVALID_REQUEST",
                            field=field,
                            reason="shared_sds",
                        ),
                    )
                )

                response = self.call(
                    "PATCH", "products/5501", json={field: "7340165034308"}
                )

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": field, "reason": "shared_sds"},
                    },
                )
                self.assertNotIn(LEAK, response.text)

    def test_unknown_reason_is_dropped(self):
        self.stub_upstream(
            httpx.Response(
                400,
                json=_envelope(
                    "INV_MGR_API_INVALID_REQUEST",
                    field="ean",
                    reason="Shared with customer 42",
                ),
            )
        )

        response = self.call("PATCH", "products/5501", json={"ean": "1"})

        self.assertEqual(response.json()["details"], {"field": "ean"})

    def test_missing_and_wrongly_typed_fields_name_the_field(self):
        for method, path, body, field in (
            ("POST", "locations", {}, "name"),
            ("POST", "locations", {"parentId": 7}, "name"),
            ("POST", "locations", {"name": None}, "name"),
            ("POST", "locations", {"name": 5}, "name"),
            ("POST", "locations", {"name": "A", "parentId": "7"}, "parentId"),
            ("POST", "locations", {"name": "A", "parentId": True}, "parentId"),
            ("POST", "locations", {"name": "A", "parentId": 7.0}, "parentId"),
            ("PATCH", "locations/12", {"description": 3}, "description"),
            ("PATCH", "products/5501", {"sku": ["a"]}, "sku"),
            ("POST", "products/5501/move", {}, "locationId"),
            ("POST", "products/5501/move", {"locationId": "14"}, "locationId"),
            ("POST", "products/5501/copy", {"locationId": None}, "locationId"),
            (
                "POST",
                "products/5501/copy",
                {"locationId": False},
                "locationId",
            ),
        ):
            with self.subTest(path=path, body=body):
                stub = self.stub_upstream()

                response = self.call(method, path, json=body)

                self.assert_refused(response, stub, 400, {"field": field})

    def test_values_are_left_to_upstream(self):
        # Blank names, lengths and id ranges are sdsadmin's rules.
        for method, path, body, forwarded, kind in (
            ("POST", "locations", {"name": " "}, {"name": " "}, "location"),
            (
                "PATCH",
                "products/5501",
                {"sku": "x" * 300},
                {"sku": "x" * 300},
                "product",
            ),
            (
                "POST",
                "products/5501/move",
                {"locationId": -1},
                {"location_id": -1},
                "product",
            ),
        ):
            with self.subTest(body=body):
                stub = self.stub_upstream(self.answer(kind))

                self.call(method, path, json=body)

                self.assertEqual(_sent(stub.requests[0]), forwarded)

    def test_body_that_is_not_an_object_is_400(self):
        for method, path, _ in CALLS:
            for content in (b"[]", b'"x"', b"7", b"null"):
                with self.subTest(path=path, content=content):
                    stub = self.stub_upstream()

                    response = self.call(
                        method,
                        path,
                        content=content,
                        headers={"Content-Type": "application/json"},
                    )

                    self.assert_refused(response, stub, 400, {"field": "body"})

    def test_malformed_json_is_400_without_field(self):
        for method, path, _ in CALLS:
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.call(
                    method,
                    path,
                    content=b'{"name": ',
                    headers={"Content-Type": "application/json"},
                )

                self.assert_refused(response, stub, 400, {})

    def test_body_over_the_cap_is_400(self):
        for method, path, _ in CALLS:
            with self.subTest(path=path):
                stub = self.stub_upstream()

                with mock.patch.object(
                    settings, "INV_MGR_MAX_JSON_BODY_BYTES", 32
                ):
                    response = self.call(method, path, json={"name": "x" * 64})

                self.assert_refused(response, stub, 400, {"field": "body"})


class PathIdTest(WriteRouteTestCase):
    def test_non_integer_ids_are_404_without_upstream_call(self):
        for raw in (
            "abc",
            "1.5",
            "-1",
            "%2B1",
            "1e3",
            "0x1f",
            "1" * 20,
            "%D9%A1",
        ):
            for template in ("locations/{}",) + PRODUCT_ID_PATHS:
                path = template.format(raw)
                method = "PATCH" if template.count("/") == 1 else "POST"
                with self.subTest(path=path):
                    stub = self.stub_upstream()

                    response = self.call(method, path, json={})

                    self.assert_refused(response, stub, 404, {})

    def test_only_the_integer_goes_upstream(self):
        stub = self.stub_upstream(self.answer("product"))

        self.call("POST", "products/0042/archive")

        self.assertEqual(
            stub.requests[0].url.path,
            library.UPSTREAM_PATH + "products/42/archive/",
        )

    def test_longest_id_is_forwarded(self):
        stub = self.stub_upstream(self.answer("product"))

        self.call("POST", "products/" + "9" * 19 + "/restore")

        self.assertEqual(
            stub.requests[0].url.path,
            library.UPSTREAM_PATH + "products/" + "9" * 19 + "/restore/",
        )

    def test_key_is_checked_before_the_id(self):
        stub = self.stub_upstream()

        response = self.client.post(
            "/inv-mgr/v1/products/abc/archive",
            headers={"X-Real-IP": self.ip},
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["message"], "KEY_MISSING")
        self.assertEqual(stub.requests, [])


class WriteErrorRowsTest(WriteRouteTestCase):
    def test_every_new_row(self):
        for path, body, upstream_status, upstream, status_code, public in (
            (
                "products/5501/copy",
                {"locationId": 14},
                400,
                _envelope("SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS"),
                409,
                {"message": "PLAN_LIMIT_REACHED", "details": {}},
            ),
            (
                "products/5501/restore",
                None,
                400,
                _envelope("SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS"),
                409,
                {"message": "PLAN_LIMIT_REACHED", "details": {}},
            ),
            (
                "products/5501/move",
                {"locationId": 14},
                409,
                _envelope("INVENTORY_LOCATION_SDS_HAS_ALREADY"),
                409,
                {"message": "ALREADY_IN_LOCATION", "details": {}},
            ),
            (
                "products/5501/move",
                {"locationId": 14},
                400,
                _envelope("INVENTORY_SUBSTANCE_CANNOT_ACCESS_ARCHIVED"),
                409,
                {"message": "PRODUCT_ARCHIVED", "details": {}},
            ),
            (
                "locations",
                {"name": "A", "parentId": 7},
                403,
                _envelope(
                    "INVENTORY_DEPARTMENT_CREATE_DEPARTMENT_PARENT_FORBIDDEN"
                ),
                403,
                {"message": "FORBIDDEN", "details": {}},
            ),
            (
                "products/5501/archive",
                None,
                403,
                _envelope("DEFAULT_NOT_PERMISSION"),
                403,
                {"message": "FORBIDDEN", "details": {}},
            ),
            (
                "locations",
                {"name": "A", "parentId": 7},
                400,
                _envelope("LOCATION_MAX_DEPTH_EXCEEDED"),
                400,
                {
                    "message": "INVALID_REQUEST",
                    "details": {"field": "parentId"},
                },
            ),
            (
                "locations",
                {"name": "A", "parentId": 7},
                400,
                _envelope("INV_MGR_API_INVALID_REQUEST", field="parent_id"),
                400,
                {
                    "message": "INVALID_REQUEST",
                    "details": {"field": "parentId"},
                },
            ),
            (
                "locations",
                {"name": "A"},
                400,
                _envelope("INV_MGR_API_INVALID_REQUEST", field="name"),
                400,
                {"message": "INVALID_REQUEST", "details": {"field": "name"}},
            ),
            (
                "products/5501/copy",
                {"locationId": 14},
                404,
                _envelope("INV_MGR_API_NOT_FOUND", ids=[14]),
                404,
                {"message": "ID_NOT_FOUND", "details": {"ids": [14]}},
            ),
            (
                "products/5501/move",
                {"locationId": 14},
                404,
                _envelope("INVENTORY_SUBSTANCE_MATCH_SDS_NOT_FOUND"),
                404,
                {"message": "ID_NOT_FOUND", "details": {}},
            ),
            (
                "products/5501/restore",
                None,
                400,
                _envelope(
                    "INVENTORY_CANNOT_UNARCHIVE_IF_LOCATION_IS_ARCHIVED"
                ),
                404,
                {"message": "ID_NOT_FOUND", "details": {}},
            ),
            (
                "products/5501/restore",
                None,
                400,
                _envelope("INVENTORY_SUBSTANCE_AUTO_CLOSED_USE_REOPEN"),
                400,
                {"message": "INVALID_REQUEST", "details": {}},
            ),
            (
                "products/5501/copy",
                {"locationId": 14},
                403,
                _envelope(
                    "INV_MGR_API_SCOPE_REQUIRED",
                    required_scope="product:write",
                ),
                403,
                {
                    "message": "SCOPE_REQUIRED",
                    "details": {"requiredScope": "product:write"},
                },
            ),
        ):
            with self.subTest(code=upstream["error_code"], path=path):
                self.stub_upstream(
                    httpx.Response(upstream_status, json=upstream)
                )

                with self.assertNoLogs("app.exceptions.inv_mgr", "WARNING"):
                    response = self.call("POST", path, json=body)

                self.assertEqual(response.status_code, status_code)
                self.assertEqual(response.json(), public)
                self.assertNotIn(LEAK, response.text)

    def test_invalid_parent_on_patch_names_parent_id(self):
        self.stub_upstream(
            httpx.Response(
                400, json=_envelope("INVENTORY_INVALID_PARENT_LOCATION")
            )
        )

        response = self.call("PATCH", "locations/12", json={"parentId": 13})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"message": "INVALID_REQUEST", "details": {"field": "parentId"}},
        )

    def test_required_external_system_field_passes_field_when_sent(self):
        for extra, details in (
            ({}, {}),
            ({"field": "external_system_id"}, {"field": "externalSystemId"}),
        ):
            with self.subTest(extra=extra):
                self.stub_upstream(
                    httpx.Response(
                        400,
                        json=_envelope(
                            "INVENTORY_SUBSTANCE_EDIT_NEW_VALUE_CANT_NOT_"
                            "EMPTY_REQUEST",
                            **extra,
                        ),
                    )
                )

                response = self.call(
                    "PATCH", "products/5501", json={"externalSystemId": ""}
                )

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {"message": "INVALID_REQUEST", "details": details},
                )

    def test_add_lock_busy_is_unavailable_with_retry_after(self):
        for path, body in (
            ("products/5501/copy", {"locationId": 14}),
            ("products/5501/restore", None),
        ):
            with self.subTest(path=path):
                self.stub_upstream(
                    httpx.Response(
                        503,
                        json=_envelope("MCP_ADD_SDS_BUSY"),
                        headers={"Retry-After": "2"},
                    )
                )

                with self.assertNoLogs("app.exceptions.inv_mgr", "WARNING"):
                    response = self.call("POST", path, json=body)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json(), {"message": "UNAVAILABLE", "details": {}}
                )
                self.assertEqual(response.headers["Retry-After"], "2")

    def test_retry_after_is_not_passed_on_a_conflict(self):
        self.stub_upstream(
            httpx.Response(
                400,
                json=_envelope("SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS"),
                headers={"Retry-After": "5"},
            )
        )

        response = self.call(
            "POST", "products/5501/copy", json={"locationId": 1}
        )

        self.assertEqual(response.status_code, 409)
        self.assertNotIn("Retry-After", response.headers)

    def test_upstream_415_is_400_body(self):
        self.stub_upstream(
            httpx.Response(
                415, json={"detail": 'Unsupported media type "text/plain".'}
            )
        )

        response = self.call("POST", "products/5501/archive")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"message": "INVALID_REQUEST", "details": {"field": "body"}},
        )


class WriteFailedKeyGuardTest(WriteRouteTestCase):
    ip = "198.51.100.77"

    def test_bad_key_on_a_write_is_counted_and_stopped_before_upstream(self):
        limit = int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])
        stub = self.stub_upstream(
            *[
                httpx.Response(401, json=_envelope("INV_MGR_API_KEY_INVALID"))
                for _ in range(limit)
            ]
        )
        headers = {"X-INV-MGR-API-KEY": "not-a-real-key"}

        for _ in range(limit):
            response = self.call(
                "POST", "products/5501/archive", headers=headers
            )
            self.assertEqual(response.status_code, 401)
        response = self.call(
            "POST",
            "products/5501/move",
            headers=headers,
            json={"locationId": 14},
        )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["message"], "RATE_LIMITED")
        self.assertIn("Retry-After", response.headers)
        self.assertEqual(len(stub.requests), limit)


WRITE_OPERATIONS = {
    ("/inv-mgr/v1/locations", "post"): ("201", set()),
    ("/inv-mgr/v1/locations/{id}", "patch"): ("200", set()),
    ("/inv-mgr/v1/products/{id}", "patch"): ("200", {"409"}),
    ("/inv-mgr/v1/products/{id}/move", "post"): ("200", {"409"}),
    ("/inv-mgr/v1/products/{id}/copy", "post"): ("201", {"409"}),
    ("/inv-mgr/v1/products/{id}/archive", "post"): ("200", set()),
    ("/inv-mgr/v1/products/{id}/restore", "post"): ("200", {"409"}),
}


class WriteOpenAPITest(WriteRouteTestCase):
    def schema(self):
        return self.client.get("/openapi.json").json()

    def test_thirty_three_inv_mgr_operations_once_each_without_422(self):
        paths = self.schema()["paths"]

        operations = [
            (path, method)
            for path, methods in paths.items()
            if path.startswith("/inv-mgr/")
            for method in methods
        ]
        self.assertEqual(len(operations), 33)
        self.assertEqual(len(set(operations)), 33)
        for path, method in operations:
            with self.subTest(path=path, method=method):
                self.assertNotIn("422", paths[path][method]["responses"])

    def test_write_operations_document_status_errors_and_examples(self):
        paths = self.schema()["paths"]

        for (path, method), (success, extra) in WRITE_OPERATIONS.items():
            with self.subTest(path=path, method=method):
                operation = paths[path][method]
                codes = set(operation["responses"])
                expected = {success, "400", "401", "403", "404", "429", "503"}
                self.assertEqual(codes, expected | extra)
                self.assertTrue(operation["summary"])
                self.assertTrue(operation["description"])
                content = operation["responses"][success]["content"]
                example = content["application/json"]["example"]
                if "/locations" in path:
                    self.assertEqual(set(example), set(LOCATION_PUBLIC))
                    self.assertIn("location:write", operation["description"])
                else:
                    self.assertEqual(
                        set(example),
                        set(PRODUCT_PUBLIC) | {"sdsId", "newerSdsId"},
                    )
                    self.assertIn("product:write", operation["description"])
                    # A null field is part of the example.
                    self.assertIn("upc", example)
                body = operation["requestBody"]["content"]["application/json"]
                self.assertIs(body["schema"]["additionalProperties"], False)
                self.assertIn("example", body)

    def test_request_bodies_and_path_ids(self):
        paths = self.schema()["paths"]

        def properties(path, method):
            body = paths[path][method]["requestBody"]
            return set(
                body["content"]["application/json"]["schema"].get(
                    "properties", {}
                )
            )

        self.assertEqual(
            properties("/inv-mgr/v1/locations", "post"), {"name", "parentId"}
        )
        self.assertEqual(
            properties("/inv-mgr/v1/locations/{id}", "patch"),
            {"name", "description", "parentId"},
        )
        self.assertEqual(
            properties("/inv-mgr/v1/products/{id}", "patch"),
            {
                "productName",
                "chemicalNameSynonyms",
                "sku",
                "externalSystemId",
                "externalSystemUrl",
                "ean",
                "upc",
            },
        )
        for path in ("move", "copy"):
            self.assertEqual(
                properties(f"/inv-mgr/v1/products/{{id}}/{path}", "post"),
                {"locationId"},
            )
        for path in ("archive", "restore"):
            self.assertEqual(
                properties(f"/inv-mgr/v1/products/{{id}}/{path}", "post"),
                set(),
            )
        for path, method in WRITE_OPERATIONS:
            if "{id}" not in path:
                continue
            with self.subTest(path=path):
                (param,) = paths[path][method]["parameters"]
                self.assertEqual(param["name"], "id")
                self.assertEqual(param["in"], "path")
                self.assertEqual(param["schema"]["type"], "integer")

    def test_descriptions_state_the_contract(self):
        paths = self.schema()["paths"]

        def text(path, method):
            return paths[path][method]["description"]

        patch = text("/inv-mgr/v1/products/{id}", "patch")
        for phrase in (
            "read-only",
            "own private SDS",
            "shared database",
            "shared_sds",
        ):
            self.assertIn(phrase, patch)
        self.assertIn("201", text("/inv-mgr/v1/products/{id}/copy", "post"))
        for path in ("copy", "restore"):
            self.assertIn(
                "PLAN_LIMIT_REACHED",
                text(f"/inv-mgr/v1/products/{{id}}/{path}", "post"),
            )
        for path in ("archive", "restore", "move"):
            self.assertIn(
                "changes nothing",
                text(f"/inv-mgr/v1/products/{{id}}/{path}", "post"),
            )
