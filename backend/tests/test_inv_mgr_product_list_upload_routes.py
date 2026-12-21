"""Contract tests of the INV MGR API product-list upload (DIMA-11408,
slice 4e): POST /product-lists, and the two stop fields it adds to every
product list (`stoppedReason`, `stoppedAtRow`).

Upstream requests, answers and error codes are those of the plan section
"sdsadmin responses (slice 4e)" and sdsadmin's
inv_mgr_api/product_list_views.py. sdsadmin is an httpx MockTransport, as
in test_inv_mgr_routes.
"""

import copy
import json
from unittest import mock

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base
from tests import test_inv_mgr_library_routes as library
from tests import test_inv_mgr_list_routes as lists
from tests import test_inv_mgr_upload_routes as upload
from tests import test_inv_mgr_write_routes as writes

import httpx  # noqa: E402

from app.core.config import settings  # noqa: E402

# isort: on

LEAK = base.LEAK
_envelope = base._envelope
_sent = writes._sent

LIMIT = int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])
UPLOAD = "product-lists"
LIST_ID = 7001

BODY = {
    "locationId": 12,
    "name": "ERP export 2026-12",
    "rows": [
        {
            "productName": "Acetone",
            "supplier": "Acme",
            "productCode": "A-100",
            "sku": "SKU-1",
            "externalSystemId": "ERP-881",
            "casNumber": "67-64-1",
        },
        {"productName": "Unknown cleaner", "supplier": "Nobody AS"},
    ],
}
# What sdsadmin gets for BODY: its own names, only the fields sent.
UPSTREAM_BODY = {
    "location_id": 12,
    "name": "ERP export 2026-12",
    "rows": [
        {
            "product_name": "Acetone",
            "supplier": "Acme",
            "product_code": "A-100",
            "sku": "SKU-1",
            "external_system_id": "ERP-881",
            "cas_no": "67-64-1",
        },
        {"product_name": "Unknown cleaner", "supplier": "Nobody AS"},
    ],
}
# sdsadmin's 202: the new list in the GET product-lists/<id>/ shape.
CREATED_UPSTREAM = {
    "id": LIST_ID,
    "name": "ERP export 2026-12",
    "status": "in_progress",
    "created_by": lists.USER_UPSTREAM,
    "created_at": "2026-12-12T10:00:00Z",
    "row_count": 0,
    "product_count": 0,
    "open_request_count": 0,
    "stopped_reason": None,
    "stopped_at_row": None,
}
CREATED_PUBLIC = {
    "id": LIST_ID,
    "name": "ERP export 2026-12",
    "status": "in_progress",
    "createdBy": {"id": 77, "name": "Olga Owner"},
    "createdAt": "2026-12-12T10:00:00Z",
    "rowCount": 0,
    "productCount": 0,
    "openRequestCount": 0,
    "stoppedReason": None,
    "stoppedAtRow": None,
}
# A raw SDS integer an upstream answer might carry by mistake.
RAW_SDS_ID = 285382


def _row(**fields):
    return {"productName": "X", "supplier": "Y", **fields}


def _body(*rows, **fields):
    return {"locationId": 12, "rows": list(rows) or [_row()], **fields}


class UploadTestCase(writes.WriteRouteTestCase):
    def setUp(self):
        super().setUp()
        # The test key has worked: no `GET me/` before the upload.
        # test_inv_mgr_fourth_review_fixes covers a key that has not.
        upload.remember_good_key()

    def post(self, body=None, path=UPLOAD, **kwargs):
        if body is not None:
            kwargs["json"] = body
        return self.call("POST", path, **kwargs)

    def accepted(self, body=None):
        return httpx.Response(202, json=body or CREATED_UPSTREAM)


class UploadTest(UploadTestCase):
    def test_upstream_call_and_public_answer(self):
        stub = self.stub_upstream(self.accepted())

        response = self.post(BODY)

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), CREATED_PUBLIC)
        (upstream,) = stub.requests
        self.assert_upstream(upstream, "POST", "product-lists/")
        self.assertEqual(_sent(upstream), UPSTREAM_BODY)
        self.assertEqual(upstream.headers["Content-Type"], "application/json")

    def test_only_the_fields_sent_are_forwarded(self):
        for body, sent in (
            (
                {"locationId": 3, "rows": [_row()]},
                {
                    "location_id": 3,
                    "rows": [{"product_name": "X", "supplier": "Y"}],
                },
            ),
            # Values are sdsadmin's to judge: blank, null on an optional
            # field, a location id of 0.
            (
                {"locationId": 0, "name": None, "rows": [_row(sku=None)]},
                {
                    "location_id": 0,
                    "name": None,
                    "rows": [
                        {"product_name": "X", "supplier": "Y", "sku": None}
                    ],
                },
            ),
            (
                {
                    "locationId": 3,
                    "rows": [_row(productName="", casNumber="<b>")],
                },
                {
                    "location_id": 3,
                    "rows": [
                        {"product_name": "", "supplier": "Y", "cas_no": "<b>"}
                    ],
                },
            ),
        ):
            with self.subTest(body=body):
                stub = self.stub_upstream(self.accepted())

                self.post(body)

                self.assertEqual(_sent(stub.requests[0]), sent)

    def test_many_rows_go_upstream_in_order_without_a_gateway_limit(self):
        # The row limit is sdsadmin's setting: the gateway sets none.
        rows = [_row(externalSystemId=f"E-{n}") for n in range(400)]
        stub = self.stub_upstream(self.accepted())

        response = self.post({"locationId": 3, "rows": rows})

        self.assertEqual(response.status_code, 202)
        sent = _sent(stub.requests[0])["rows"]
        self.assertEqual(
            [row["external_system_id"] for row in sent],
            [f"E-{n}" for n in range(400)],
        )

    def test_upstream_fields_outside_the_schema_are_dropped(self):
        self.stub_upstream(
            self.accepted(
                {
                    **CREATED_UPSTREAM,
                    "sds_id": RAW_SDS_ID,
                    "email": "olga@example.test",
                    "file": "/media/import.xlsx",
                    "link": "https://example.test/x",
                    "created_by": {
                        **lists.USER_UPSTREAM,
                        **lists.USER_NOT_PUBLISHED,
                    },
                }
            )
        )

        response = self.post(BODY)

        self.assertEqual(response.json(), CREATED_PUBLIC)
        for text in (str(RAW_SDS_ID), "example.test", "/media/", "http"):
            self.assertNotIn(text, response.text)

    def test_a_success_status_other_than_202_is_unavailable(self):
        for up_status in (200, 201):
            with self.subTest(status=up_status):
                self.stub_upstream(
                    httpx.Response(up_status, json=CREATED_UPSTREAM)
                )

                response = self.post(BODY)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json(), {"message": "UNAVAILABLE", "details": {}}
                )

    def test_an_answer_that_does_not_fit_is_unavailable(self):
        for body in ({"id": LIST_ID}, [], {**CREATED_UPSTREAM, "id": "x"}):
            with self.subTest(body=body):
                self.stub_upstream(httpx.Response(202, json=body))

                response = self.post(BODY)

                self.assertEqual(response.status_code, 503)

    def test_trailing_slash_is_served_not_redirected(self):
        stub = self.stub_upstream(self.accepted())

        response = self.client.post(
            "/inv-mgr/v1/product-lists/",
            json=BODY,
            headers={"X-Real-IP": self.ip, **library.KEY_HEADER},
            follow_redirects=False,
        )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(len(stub.requests), 1)

    def test_query_parameters_are_refused(self):
        stub = self.stub_upstream()

        response = self.post(BODY, params={"location_id": "99"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {
                "message": "INVALID_REQUEST",
                "details": {"field": "location_id"},
            },
        )
        self.assertEqual(stub.requests, [])

    def test_key_is_checked_before_the_body(self):
        stub = self.stub_upstream()

        response = self.client.post(
            "/inv-mgr/v1/product-lists",
            json={"bad": 1},
            headers={"X-Real-IP": "192.0.2.80"},
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["message"], "KEY_MISSING")
        self.assertEqual(stub.requests, [])

    def test_the_reads_are_unchanged(self):
        stub = self.stub_upstream(
            httpx.Response(200, json=lists._page(lists.LIST_UPSTREAM))
        )

        response = self.call("GET", UPLOAD)

        self.assertEqual(response.status_code, 200)
        self.assert_upstream(stub.requests[0], "GET", "product-lists/")
        self.assertIsNone(_sent(stub.requests[0]))


class StrictBodyTest(UploadTestCase):
    def test_unknown_and_snake_case_top_level_fields_are_400(self):
        for body, field in (
            ({**_body(), "location_id": 12}, "location_id"),
            ({"location_id": 12, "rows": [_row()]}, "location_id"),
            ({**_body(), "auto_match": True}, "auto_match"),
            ({**_body(), "file": "x"}, "file"),
            ({**_body(), "Rows": []}, "Rows"),
            # First alphabetically, as sdsadmin.
            ({**_body(), "zeta": 1, "Alpha": 1}, "Alpha"),
        ):
            with self.subTest(body=body):
                stub = self.stub_upstream()

                response = self.post(body)

                self.assert_refused(response, stub, 400, {"field": field})

    def test_unknown_and_snake_case_row_fields_name_the_row(self):
        for rows, field, row in (
            ([_row(ean="7340165034308")], "ean", 0),
            ([_row(upc="1")], "upc", 0),
            ([_row(), _row(product_name="X")], "product_name", 1),
            ([_row(cas_no="1")], "cas_no", 0),
            ([_row(casNo="1")], "casNo", 0),
            ([_row(externalSystemID="1")], "externalSystemID", 0),
            ([_row(locationId=12)], "locationId", 0),
            ([_row(), _row(), _row(amount=3)], "amount", 2),
            # First alphabetically within the row.
            ([_row(zeta=1, Alpha=1)], "Alpha", 0),
            # The first bad row, in order.
            ([_row(sku=1), _row(ean="1")], "sku", 0),
        ):
            with self.subTest(rows=rows):
                stub = self.stub_upstream()

                response = self.post(_body(*rows))

                self.assert_refused(
                    response, stub, 400, {"field": field, "row": row}
                )

    def test_an_unknown_row_field_is_named_before_a_missing_or_bad_one(self):
        stub = self.stub_upstream()

        response = self.post(_body({"productName": 5, "ean": "1"}))

        self.assert_refused(response, stub, 400, {"field": "ean", "row": 0})

    def test_missing_and_wrongly_typed_top_level_fields(self):
        for body, field in (
            ({}, "locationId"),
            (None, "locationId"),
            ({"rows": [_row()]}, "locationId"),
            ({"locationId": 12}, "rows"),
            (_body(locationId="12"), "locationId"),
            (_body(locationId=True), "locationId"),
            (_body(locationId=1.0), "locationId"),
            (_body(locationId=None), "locationId"),
            (_body(name=5), "name"),
            (_body(name=["x"]), "name"),
            ({"locationId": 12, "rows": []}, "rows"),
            ({"locationId": 12, "rows": None}, "rows"),
            ({"locationId": 12, "rows": "x"}, "rows"),
            ({"locationId": 12, "rows": _row()}, "rows"),
            ({"locationId": 12, "rows": 3}, "rows"),
        ):
            with self.subTest(body=body):
                stub = self.stub_upstream()

                response = self.post(body)

                self.assert_refused(response, stub, 400, {"field": field})

    def test_missing_and_wrongly_typed_row_fields_name_the_row(self):
        for rows, field, row in (
            ([{"supplier": "Y"}], "productName", 0),
            ([_row(), {"productName": "X"}], "supplier", 1),
            ([{}], "productName", 0),
            ([_row(productName=None)], "productName", 0),
            ([_row(productName=5)], "productName", 0),
            ([_row(supplier=None)], "supplier", 0),
            ([_row(supplier=["Y"])], "supplier", 0),
            ([_row(productCode=1)], "productCode", 0),
            ([_row(sku=True)], "sku", 0),
            ([_row(externalSystemId=881)], "externalSystemId", 0),
            ([_row(), _row(casNumber=6764)], "casNumber", 1),
            ([_row(casNumber={"x": 1})], "casNumber", 0),
            # A row that is not an object (pairs are never read as one).
            ([_row(), "x"], "rows", 1),
            ([None], "rows", 0),
            ([[["productName", "X"], ["supplier", "Y"]]], "rows", 0),
            ([7], "rows", 0),
        ):
            with self.subTest(rows=rows):
                stub = self.stub_upstream()

                response = self.post(_body(*rows))

                self.assert_refused(
                    response, stub, 400, {"field": field, "row": row}
                )

    def test_body_that_is_not_an_object_is_400(self):
        for content in (b"[]", b'"x"', b"7", b"null"):
            with self.subTest(content=content):
                stub = self.stub_upstream()

                response = self.post(
                    content=content,
                    headers={"Content-Type": "application/json"},
                )

                self.assert_refused(response, stub, 400, {"field": "body"})

    def test_malformed_json_is_400_without_field(self):
        stub = self.stub_upstream()

        response = self.post(
            content=b'{"locationId": 12, "rows": [',
            headers={"Content-Type": "application/json"},
        )

        self.assert_refused(response, stub, 400, {})

    def test_body_over_the_cap_is_400(self):
        stub = self.stub_upstream()

        with mock.patch.object(
            settings, "INV_MGR_MAX_PRODUCT_LIST_BODY_BYTES", 32
        ):
            response = self.post(BODY)

        self.assert_refused(response, stub, 400, {"field": "body"})

    def test_the_cap_is_the_largest_body_the_gateway_reads(self):
        self.assertEqual(
            settings.INV_MGR_MAX_PRODUCT_LIST_BODY_BYTES,
            settings.INV_MGR_MAX_PDF_BYTES,
        )
        self.assertGreater(
            settings.INV_MGR_MAX_PRODUCT_LIST_BODY_BYTES,
            settings.INV_MGR_MAX_JSON_BODY_BYTES,
        )

    def test_a_400_row_list_of_longest_fields_fits(self):
        # sdsadmin's field limits: name, supplier and SKU 255, product
        # code and CAS number 1024, external id 2048
        row = _row(
            productName="n" * 255,
            supplier="s" * 255,
            productCode="c" * 1024,
            sku="k" * 255,
            externalSystemId="e" * 2048,
            casNumber="a" * 1024,
        )
        content = json.dumps({"locationId": 12, "rows": [row] * 400})
        self.assertLess(
            len(content.encode()),
            settings.INV_MGR_MAX_PRODUCT_LIST_BODY_BYTES,
        )

    def test_a_body_over_the_json_cap_goes_upstream(self):
        rows = [_row(sku="x" * 200) for _ in range(400)]
        content = json.dumps({"locationId": 12, "rows": rows}).encode()
        self.assertGreater(len(content), settings.INV_MGR_MAX_JSON_BODY_BYTES)
        stub = self.stub_upstream(self.accepted())

        response = self.post(
            content=content, headers={"Content-Type": "application/json"}
        )

        self.assertEqual(response.status_code, 202)
        (upstream,) = stub.requests
        self.assertEqual(len(_sent(upstream)["rows"]), 400)

    def test_other_routes_keep_the_json_cap(self):
        content = json.dumps(
            {"ids": [1], "filler": "x" * settings.INV_MGR_MAX_JSON_BODY_BYTES}
        ).encode()
        stub = self.stub_upstream()

        response = self.call(
            "POST",
            "products/sds",
            content=content,
            headers={"Content-Type": "application/json"},
        )

        self.assert_refused(response, stub, 400, {"field": "body"})

    def test_declared_length_over_the_cap_is_400_before_reading(self):
        stub = self.stub_upstream()

        response = self.post(
            content=b"{}",
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(
                    settings.INV_MGR_MAX_PRODUCT_LIST_BODY_BYTES + 1
                ),
            },
        )

        self.assert_refused(response, stub, 400, {"field": "body"})


class ErrorRowsTest(UploadTestCase):
    def assert_error(self, upstream, status_code, public, headers=None):
        upstream_status, upstream_body = upstream
        self.stub_upstream(
            httpx.Response(
                upstream_status, json=upstream_body, headers=headers
            )
        )

        with self.assertNoLogs("app.exceptions.inv_mgr", "WARNING"):
            response = self.post(BODY)

        self.assertEqual(response.status_code, status_code)
        self.assertEqual(response.json(), public)
        self.assertNotIn(LEAK, response.text)
        self.assertNotIn(str(RAW_SDS_ID), response.text)
        return response

    def test_row_errors_name_the_public_field_and_the_row(self):
        for upstream_field, public_field in (
            ("product_name", "productName"),
            ("supplier", "supplier"),
            ("product_code", "productCode"),
            ("sku", "sku"),
            ("external_system_id", "externalSystemId"),
            ("cas_no", "casNumber"),
            ("rows", "rows"),
        ):
            with self.subTest(field=upstream_field):
                self.assert_error(
                    (
                        400,
                        _envelope(
                            "INV_MGR_API_INVALID_REQUEST",
                            field=upstream_field,
                            row=3,
                        ),
                    ),
                    400,
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": public_field, "row": 3},
                    },
                )

    def test_html_in_a_row_names_the_field_the_row_and_the_reason(self):
        self.assert_error(
            (
                400,
                _envelope(
                    "INV_MGR_API_INVALID_REQUEST",
                    field="product_name",
                    row=0,
                    reason="html",
                ),
            ),
            400,
            {
                "message": "INVALID_REQUEST",
                "details": {
                    "field": "productName",
                    "row": 0,
                    "reason": "html",
                },
            },
        )

    def test_row_is_an_integer_of_zero_or_more_or_absent(self):
        for row, public in (
            (0, {"row": 0}),
            (199, {"row": 199}),
            (-1, {}),
            ("3", {}),
            (True, {}),
            (1.0, {}),
            (None, {}),
            ([1], {}),
        ):
            with self.subTest(row=row):
                self.assert_error(
                    (
                        400,
                        _envelope(
                            "INV_MGR_API_INVALID_REQUEST", field="sku", row=row
                        ),
                    ),
                    400,
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": "sku", **public},
                    },
                )

    def test_top_level_field_errors(self):
        for upstream_field, public_field in (
            ("location_id", "locationId"),
            ("name", "name"),
            ("rows", "rows"),
            ("body", "body"),
        ):
            with self.subTest(field=upstream_field):
                self.assert_error(
                    (
                        400,
                        _envelope(
                            "INV_MGR_API_INVALID_REQUEST", field=upstream_field
                        ),
                    ),
                    400,
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": public_field},
                    },
                )

    def test_too_many_rows_is_limit_too_high_with_field_and_max(self):
        for upstream_max, public in (
            # max = the customer's plan SDS limit
            (400, {"field": "rows", "max": 400}),
            # a plan with no limit: the ceiling
            (30000, {"field": "rows", "max": 30000}),
            (None, {"field": "rows"}),
            ("400", {"field": "rows"}),
        ):
            with self.subTest(max=upstream_max):
                self.assert_error(
                    (
                        400,
                        _envelope(
                            "INV_MGR_API_LIMIT_TOO_HIGH",
                            field="rows",
                            max=upstream_max,
                        ),
                    ),
                    400,
                    {"message": "LIMIT_TOO_HIGH", "details": public},
                )

    def test_the_other_upstream_codes(self):
        for upstream, status_code, public in (
            (
                (400, _envelope("SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS")),
                409,
                {"message": "PLAN_LIMIT_REACHED", "details": {}},
            ),
            (
                (403, _envelope("DEFAULT_NOT_PERMISSION")),
                403,
                {"message": "FORBIDDEN", "details": {}},
            ),
            (
                (
                    403,
                    _envelope(
                        "INV_MGR_API_SCOPE_REQUIRED",
                        required_scope="product_list:write",
                    ),
                ),
                403,
                {
                    "message": "SCOPE_REQUIRED",
                    "details": {"requiredScope": "product_list:write"},
                },
            ),
            (
                (
                    403,
                    _envelope(
                        "INV_MGR_API_SCOPE_REQUIRED",
                        required_scope="product:write",
                    ),
                ),
                403,
                {
                    "message": "SCOPE_REQUIRED",
                    "details": {"requiredScope": "product:write"},
                },
            ),
            (
                (403, _envelope("MCP_TRIAL_NOT_INCLUDED")),
                403,
                {"message": "PLAN_REQUIRED", "details": {}},
            ),
        ):
            with self.subTest(code=upstream[1]["error_code"]):
                self.assert_error(upstream, status_code, public)

    def test_an_upload_in_progress_is_409_with_its_id(self):
        for upstream_id, public_id in (
            (LIST_ID, LIST_ID),
            # another call is still storing its list
            (None, None),
            ("7001", None),
            (True, None),
            (0, None),
        ):
            with self.subTest(product_list_id=upstream_id):
                self.assert_error(
                    (
                        409,
                        _envelope(
                            "INV_MGR_API_PRODUCT_LIST_IN_PROGRESS",
                            product_list_id=upstream_id,
                        ),
                    ),
                    409,
                    {
                        "message": "PRODUCT_LIST_IN_PROGRESS",
                        "details": {"productListId": public_id},
                    },
                )

    def test_heavy_bucket_429_passes_retry_after(self):
        response = self.assert_error(
            (429, _envelope("INV_MGR_API_RATE_LIMITED", limit="heavy")),
            429,
            {"message": "RATE_LIMITED", "details": {"limit": "heavy"}},
            headers={"Retry-After": "120"},
        )

        self.assertEqual(response.headers.get("Retry-After"), "120")

    def test_a_serializer_error_without_a_code_names_no_field(self):
        self.stub_upstream(httpx.Response(400, json={"rows": ["Too many."]}))

        response = self.post(BODY)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"message": "INVALID_REQUEST", "details": {}}
        )


class NotFoundIdsTest(UploadTestCase):
    def not_found(self, body, ids):
        self.stub_upstream(
            httpx.Response(
                404, json=_envelope("INV_MGR_API_NOT_FOUND", ids=ids)
            )
        )
        response = self.post(body)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["message"], "ID_NOT_FOUND")
        return response.json()["details"]

    def test_names_only_the_location_id_sent(self):
        for ids, expected in (
            ([12], {"ids": [12]}),
            ([13], {}),
            ([RAW_SDS_ID], {}),
            (["12"], {}),
            ([True], {}),
            ([12, 7], {"ids": [12]}),
        ):
            with self.subTest(ids=ids):
                self.assertEqual(self.not_found(BODY, ids), expected)

    def test_an_upstream_404_without_ids_has_empty_details(self):
        for body in (
            _envelope("INV_MGR_API_NOT_FOUND"),
            _envelope("DEFAULT_NOT_FOUND"),
        ):
            with self.subTest(body=body):
                self.stub_upstream(httpx.Response(404, json=body))

                response = self.post(BODY)

                self.assertEqual(
                    response.json(), {"message": "ID_NOT_FOUND", "details": {}}
                )


class StopFieldsTest(UploadTestCase):
    """`stoppedReason` and `stoppedAtRow` on the upload answer and on
    `GET /product-lists` and `GET /product-lists/{id}`."""

    def answers(self, stop):
        """The public list item of each of the three routes, for an
        upstream list carrying `stop`."""
        item = {**lists.LIST_UPSTREAM, **stop}
        found = []
        for method, path, upstream in (
            ("POST", UPLOAD, httpx.Response(202, json=item)),
            ("GET", UPLOAD, httpx.Response(200, json=lists._page(item))),
            ("GET", f"{UPLOAD}/501", httpx.Response(200, json=item)),
        ):
            self.stub_upstream(upstream)
            kwargs = {"json": BODY} if method == "POST" else {}
            response = self.call(method, path, **kwargs)
            self.assertIn(response.status_code, (200, 202))
            body = response.json()
            found.append(body["items"][0] if "items" in body else body)
        return found

    def test_a_stop_passes_on_every_route(self):
        for reason in ("quota_exceeded", "plan_limit_reached"):
            with self.subTest(reason=reason):
                for item in self.answers(
                    {"stopped_reason": reason, "stopped_at_row": 4}
                ):
                    self.assertEqual(
                        item,
                        {
                            **lists.LIST_PUBLIC,
                            "stoppedReason": reason,
                            "stoppedAtRow": 4,
                        },
                    )

    def test_no_stop_is_null_also_when_not_sent(self):
        for stop in (
            {},
            {"stopped_reason": None, "stopped_at_row": None},
        ):
            with self.subTest(stop=stop):
                for item in self.answers(stop):
                    self.assertEqual(item, lists.LIST_PUBLIC)

    def test_an_unknown_reason_is_null(self):
        for reason in (
            "busy",
            "QUOTA_EXCEEDED",
            "",
            1,
            True,
            ["quota_exceeded"],
            {"reason": "quota_exceeded"},
        ):
            with self.subTest(reason=reason):
                for item in self.answers(
                    {"stopped_reason": reason, "stopped_at_row": 2}
                ):
                    self.assertIsNone(item["stoppedReason"])
                    self.assertEqual(item["stoppedAtRow"], 2)

    def test_a_row_that_is_not_an_integer_of_zero_or_more_is_null(self):
        for row, public in (
            (0, 0),
            (199, 199),
            (-1, None),
            ("4", None),
            (4.0, None),
            (True, None),
            ([4], None),
        ):
            with self.subTest(row=row):
                for item in self.answers(
                    {"stopped_reason": "quota_exceeded", "stopped_at_row": row}
                ):
                    self.assertEqual(item["stoppedReason"], "quota_exceeded")
                    self.assertEqual(item["stoppedAtRow"], public)


class FailedKeyGuardTest(UploadTestCase):
    ip = "198.51.100.150"

    def test_plan_and_permission_refusals_never_count_against_the_key(self):
        for number, refusal in enumerate(
            (
                httpx.Response(
                    400,
                    json=_envelope("SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS"),
                ),
                httpx.Response(403, json=_envelope("DEFAULT_NOT_PERMISSION")),
                httpx.Response(
                    403,
                    json=_envelope(
                        "INV_MGR_API_SCOPE_REQUIRED",
                        required_scope="product:write",
                    ),
                ),
                httpx.Response(
                    404, json=_envelope("INV_MGR_API_NOT_FOUND", ids=[12])
                ),
                httpx.Response(
                    400,
                    json=_envelope(
                        "INV_MGR_API_LIMIT_TOO_HIGH", field="rows", max=200
                    ),
                ),
                httpx.Response(
                    400,
                    json=_envelope(
                        "INV_MGR_API_INVALID_REQUEST",
                        field="sku",
                        row=1,
                        reason="html",
                    ),
                ),
                httpx.Response(
                    429,
                    json=_envelope("INV_MGR_API_RATE_LIMITED", limit="heavy"),
                    headers={"Retry-After": "60"},
                ),
                httpx.Response(
                    409,
                    json=_envelope(
                        "INV_MGR_API_PRODUCT_LIST_IN_PROGRESS",
                        product_list_id=LIST_ID,
                    ),
                ),
            )
        ):
            with self.subTest(refusal=number):
                self.ip = f"198.51.100.{160 + number}"
                stub = self.stub_upstream(
                    *[copy.copy(refusal) for _ in range(LIMIT + 1)],
                    self.accepted(),
                )

                for _ in range(LIMIT + 1):
                    response = self.post(BODY)
                    self.assertNotEqual(response.status_code, 401)
                    self.assertNotEqual(
                        response.json()["details"].get("limit"),
                        "failed_key_ip",
                    )
                response = self.post(BODY)

                self.assertEqual(response.status_code, 202)
                self.assertEqual(len(stub.requests), LIMIT + 2)

    def test_a_refused_key_still_counts(self):
        stub = self.stub_upstream(
            *[
                httpx.Response(401, json=_envelope("INV_MGR_API_KEY_INVALID"))
                for _ in range(LIMIT)
            ]
        )

        for _ in range(LIMIT):
            self.assertEqual(self.post(BODY).status_code, 401)
        response = self.post(BODY)

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.json()["details"], {"limit": "failed_key_ip"}
        )
        self.assertEqual(len(stub.requests), LIMIT)

    def test_demo_key_never_goes_upstream(self):
        stub = self.stub_upstream()
        with mock.patch.object(settings, "SDS_API_KEY", base.DEMO_KEY):
            response = self.client.post(
                "/inv-mgr/v1/product-lists",
                json=BODY,
                headers={
                    "X-Real-IP": "192.0.2.81",
                    "X-INV-MGR-API-KEY": base.DEMO_KEY,
                },
            )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["message"], "KEY_INVALID")
        self.assertEqual(stub.requests, [])


class OpenAPITest(UploadTestCase):
    def operation(self):
        schema = self.client.get("/openapi.json").json()
        return schema["paths"]["/inv-mgr/v1/product-lists"]["post"]

    def test_responses_examples_and_no_422(self):
        operation = self.operation()

        self.assertEqual(
            set(operation["responses"]),
            {"202", "400", "401", "403", "404", "409", "429", "503", "504"},
        )
        self.assertTrue(operation["summary"])
        self.assertEqual(operation["tags"], ["INV MGR API"])
        self.assertEqual(operation["security"], [{"InvMgrApiKey": []}])
        example = operation["responses"]["202"]["content"]["application/json"][
            "example"
        ]
        self.assertEqual(set(example), set(CREATED_PUBLIC))
        self.assertEqual(example["status"], "in_progress")
        self.assertIsNone(example["stoppedReason"])
        self.assertIsNone(example["stoppedAtRow"])
        self.assertIn("heavy", operation["responses"]["429"]["description"])
        for code in ("LIMIT_TOO_HIGH", "details.max", "details.row", "html"):
            self.assertIn(code, operation["responses"]["400"]["description"])
        conflicts = operation["responses"]["409"]["description"]
        self.assertNotIn("PLAN_LIMIT_REACHED", conflicts)
        for code in (
            "PRODUCT_LIST_IN_PROGRESS",
            "details.productListId",
        ):
            self.assertIn(code, conflicts)

    def test_request_body_is_closed_at_both_levels(self):
        body = self.operation()["requestBody"]["content"]["application/json"]
        schema = body["schema"]

        self.assertNotIn("definitions", schema)
        self.assertNotIn("$ref", json.dumps(schema))
        self.assertIs(schema["additionalProperties"], False)
        self.assertEqual(
            set(schema["properties"]), {"locationId", "name", "rows"}
        )
        self.assertEqual(set(schema["required"]), {"locationId", "rows"})
        rows = schema["properties"]["rows"]
        self.assertEqual(rows["minItems"], 1)
        self.assertNotIn("maxItems", rows)
        row = rows["items"]
        self.assertIs(row["additionalProperties"], False)
        self.assertEqual(
            set(row["properties"]),
            {
                "productName",
                "supplier",
                "productCode",
                "sku",
                "externalSystemId",
                "casNumber",
            },
        )
        self.assertEqual(set(row["required"]), {"productName", "supplier"})
        self.assertEqual(set(body["example"]["rows"][0]), set(BODY["rows"][0]))

    def test_description_states_the_contract(self):
        description = self.operation()["description"]
        for phrase in (
            "**202**",
            "`in_progress`",
            "`GET /product-lists/{id}` until `status` is `completed`",
            "`GET /product-lists/{id}/items`",
            "`productId` or `sdsRequestId`",
            "`externalSystemId`",
            "only when its SDS is new to the company's library",
            "open SDS request",
            "`stoppedReason`",
            "`stoppedAtRow`",
            "0-based index",
            "Sending the same list again makes a new list",
            "rows already in the location are skipped",
            "are merged",
            "`ean` and `upc` cannot be set here",
            "`PATCH /products/{id}`",
            "`product_list:write` and `product:write`",
            "Owner or Admin",
            "as many rows as the plan's SDS limit",
            "`LIMIT_TOO_HIGH`",
            "`details.max`",
            "25 MB",
            "in the order sent",
            "several calls",
            "10 calls per 3 minutes per company",
            "30,000 rows for a plan without an SDS limit",
            "One upload at a time per company",
            "`PRODUCT_LIST_IN_PROGRESS`",
            "Lists made in the Inventory Manager app do not count",
        ):
            self.assertIn(phrase, description)

    def test_list_reads_document_the_stop_fields(self):
        schema = self.client.get("/openapi.json").json()
        properties = schema["components"]["schemas"]["ProductListSchema"][
            "properties"
        ]

        for name in ("stoppedReason", "stoppedAtRow"):
            self.assertIn(name, properties)
        self.assertIn(
            "quota_exceeded", properties["stoppedReason"]["description"]
        )
        self.assertIn(
            "plan_limit_reached", properties["stoppedReason"]["description"]
        )
