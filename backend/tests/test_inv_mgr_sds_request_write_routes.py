"""Contract tests of the INV MGR API writes of SDS requests (DIMA-11408,
slice 4b): POST /sds-requests and POST /sds-requests/{id}/match.

Upstream requests, answers and error codes are those of the plan section
"sdsadmin responses (slice 4b)" and sdsadmin's
inv_mgr_api/sds_request_views.py. sdsadmin is an httpx MockTransport, as
in test_inv_mgr_routes. Public SDS ids are opaque tokens: only the
decrypted integer goes upstream, and no raw SDS integer ever comes back.
"""

import copy
from unittest import mock

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base
from tests import test_inv_mgr_library_routes as library
from tests import test_inv_mgr_list_routes as lists
from tests import test_inv_mgr_write_routes as writes

import httpx  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.utils import encrypt_number  # noqa: E402

# isort: on

LEAK = base.LEAK
_envelope = base._envelope
_sds_id = library._sds_id
_sent = writes._sent

SDS_ID = 285382
REQUEST_ID = 9101
LIMIT = int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])

# A new request: sdsadmin's slice 4a item, status not set yet.
CREATED_UPSTREAM = {
    **lists.REQUEST_UPSTREAM,
    "external_system_id": None,
    "status": None,
}
CREATED_PUBLIC = {
    **lists.REQUEST_PUBLIC,
    "externalSystemId": None,
    "status": None,
}
# The matched request is the product, with the same id.
PRODUCT_UPSTREAM = {**writes.PRODUCT_UPSTREAM, "id": REQUEST_ID}
PRODUCT_PUBLIC = {**writes.PRODUCT_PUBLIC, "id": REQUEST_ID}
MATCH_UPSTREAM = {
    "sds_request_id": REQUEST_ID,
    "sds_request_status": "completed",
    "product": PRODUCT_UPSTREAM,
}


def _token(number, key=None):
    return encrypt_number(number, key or settings.SECRET_KEY).decode()


SDS_TOKEN = _token(SDS_ID)
# Every SDS integer the upstream fixtures hold.
RAW_SDS_IDS = {str(SDS_ID), str(PRODUCT_UPSTREAM["newer_sds_id"])}

CREATE = "sds-requests"
MATCH = f"sds-requests/{REQUEST_ID}/match"
CREATE_BODY = {
    "locationId": 12,
    "productName": "Acetone req",
    "supplier": "Acme",
    "productCode": "A-1",
    "language": "no",
}
MATCH_BODY = {"sdsId": SDS_TOKEN}
# (public path, public body) of each route.
CALLS = ((CREATE, CREATE_BODY), (MATCH, MATCH_BODY))


class SdsRequestWriteTestCase(writes.WriteRouteTestCase):
    def post(self, path, body=None, **kwargs):
        if body is not None:
            kwargs["json"] = body
        return self.call("POST", path, **kwargs)

    def assert_no_raw_sds_id(self, response):
        for raw in RAW_SDS_IDS:
            self.assertNotIn(raw, response.text)


class CreateTest(SdsRequestWriteTestCase):
    def test_upstream_call_and_public_answer(self):
        stub = self.stub_upstream(httpx.Response(201, json=CREATED_UPSTREAM))

        response = self.post(CREATE, CREATE_BODY)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), CREATED_PUBLIC)
        (upstream,) = stub.requests
        self.assert_upstream(upstream, "POST", "sds-requests/")
        self.assertEqual(
            _sent(upstream),
            {
                "location_id": 12,
                "product_name": "Acetone req",
                "supplier": "Acme",
                "product_code": "A-1",
                "language": "no",
            },
        )
        self.assertEqual(upstream.headers["Content-Type"], "application/json")

    def test_only_the_fields_sent_are_forwarded(self):
        for body, sent in (
            (
                {"locationId": 3, "productName": "X"},
                {"location_id": 3, "product_name": "X"},
            ),
            # "" is no code: sdsadmin's to judge, forwarded as sent.
            (
                {"locationId": 3, "productName": "X", "productCode": ""},
                {"location_id": 3, "product_name": "X", "product_code": ""},
            ),
            # Values are sdsadmin's to judge (it refuses null by name).
            (
                {"locationId": 3, "productName": "X", "supplier": None},
                {"location_id": 3, "product_name": "X", "supplier": None},
            ),
            (
                {"locationId": 0, "productName": ""},
                {"location_id": 0, "product_name": ""},
            ),
        ):
            with self.subTest(body=body):
                stub = self.stub_upstream(
                    httpx.Response(201, json=CREATED_UPSTREAM)
                )

                self.post(CREATE, body)

                self.assertEqual(_sent(stub.requests[0]), sent)

    def test_upstream_fields_outside_the_schema_are_dropped(self):
        self.stub_upstream(
            httpx.Response(
                201,
                json={
                    **CREATED_UPSTREAM,
                    "sds_id": SDS_ID,
                    "email": "olga@example.test",
                    "created_by": {
                        **CREATED_UPSTREAM["created_by"],
                        **lists.USER_NOT_PUBLISHED,
                    },
                },
            )
        )

        response = self.post(CREATE, CREATE_BODY)

        self.assertEqual(response.json(), CREATED_PUBLIC)
        self.assert_no_raw_sds_id(response)
        self.assertNotIn("example.test", response.text)

    def test_a_success_status_other_than_201_is_unavailable(self):
        for up_status in (200, 202):
            with self.subTest(status=up_status):
                self.stub_upstream(
                    httpx.Response(up_status, json=CREATED_UPSTREAM)
                )

                response = self.post(CREATE, CREATE_BODY)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json(), {"message": "UNAVAILABLE", "details": {}}
                )


class MatchTest(SdsRequestWriteTestCase):
    def test_upstream_call_and_public_answer(self):
        stub = self.stub_upstream(httpx.Response(200, json=MATCH_UPSTREAM))

        response = self.post(MATCH, MATCH_BODY)

        self.assertEqual(response.status_code, 200)
        (upstream,) = stub.requests
        self.assert_upstream(
            upstream, "POST", f"sds-requests/{REQUEST_ID}/match/"
        )
        self.assertEqual(_sent(upstream), {"sds_id": SDS_ID})
        answer = response.json()
        self.assertEqual(
            set(answer), {"sdsRequestId", "sdsRequestStatus", "product"}
        )
        self.assertEqual(answer["sdsRequestId"], REQUEST_ID)
        self.assertEqual(answer["sdsRequestStatus"], "completed")
        product = answer["product"]
        self.assertEqual(_sds_id(product.pop("sdsId")), SDS_ID)
        self.assertEqual(
            _sds_id(product.pop("newerSdsId")),
            PRODUCT_UPSTREAM["newer_sds_id"],
        )
        self.assertEqual(product, PRODUCT_PUBLIC)
        self.assert_no_raw_sds_id(response)

    def test_use_sds_data_is_forwarded_only_when_sent(self):
        for value in (True, False):
            with self.subTest(value=value):
                stub = self.stub_upstream(
                    httpx.Response(200, json=MATCH_UPSTREAM)
                )

                self.post(MATCH, {"sdsId": SDS_TOKEN, "useSdsData": value})

                self.assertEqual(
                    _sent(stub.requests[0]),
                    {"sds_id": SDS_ID, "use_sds_data": value},
                )

    def test_any_token_of_the_same_sds_is_accepted(self):
        for token in (_token(SDS_ID), _token(SDS_ID)):
            with self.subTest(token=token):
                stub = self.stub_upstream(
                    httpx.Response(200, json=MATCH_UPSTREAM)
                )

                self.post(MATCH, {"sdsId": token})

                self.assertEqual(_sent(stub.requests[0]), {"sds_id": SDS_ID})

    def test_upstream_fields_outside_the_schema_are_dropped(self):
        self.stub_upstream(
            httpx.Response(
                200,
                json={
                    **MATCH_UPSTREAM,
                    "sds_id": SDS_ID,
                    "product": {
                        **PRODUCT_UPSTREAM,
                        "linked_sds_pdf_id": SDS_ID,
                    },
                },
            )
        )

        response = self.post(MATCH, MATCH_BODY)

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("sdsId", response.json())
        self.assertNotIn("linkedSdsPdfId", response.json()["product"])
        self.assert_no_raw_sds_id(response)

    def test_unexpected_status_or_shape_is_unavailable(self):
        for up_status, body in (
            (201, MATCH_UPSTREAM),
            (200, {**MATCH_UPSTREAM, "product": None}),
            (200, {"sds_request_id": REQUEST_ID}),
        ):
            with self.subTest(status=up_status, body=body):
                self.stub_upstream(httpx.Response(up_status, json=body))

                response = self.post(MATCH, MATCH_BODY)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json(), {"message": "UNAVAILABLE", "details": {}}
                )
                self.assert_no_raw_sds_id(response)


class BothRoutesTest(SdsRequestWriteTestCase):
    def answer(self, path):
        if path == CREATE:
            return httpx.Response(201, json=CREATED_UPSTREAM)
        return httpx.Response(200, json=MATCH_UPSTREAM)

    def test_trailing_slash_is_served_not_redirected(self):
        for path, body in CALLS:
            with self.subTest(path=path):
                stub = self.stub_upstream(self.answer(path))

                response = self.client.post(
                    f"/inv-mgr/v1/{path}/",
                    json=body,
                    headers={"X-Real-IP": self.ip, **library.KEY_HEADER},
                    follow_redirects=False,
                )

                self.assertIn(response.status_code, (200, 201))
                self.assertEqual(len(stub.requests), 1)

    def test_query_parameters_are_refused(self):
        # As on every route: a query parameter the route does not take is
        # 400, the first alphabetically, and nothing goes upstream.
        for path, body in CALLS:
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.post(
                    path, body, params={"locationId": "99", "sds_id": "1"}
                )

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json()["details"], {"field": "locationId"}
                )
                self.assertEqual(stub.requests, [])

    def test_key_is_checked_before_the_id_and_the_body(self):
        for number, path in enumerate(
            (CREATE, MATCH, "sds-requests/abc/match")
        ):
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.client.post(
                    f"/inv-mgr/v1/{path}",
                    json={"bad": 1},
                    headers={"X-Real-IP": f"192.0.2.{60 + number}"},
                )

                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["message"], "KEY_MISSING")
                self.assertEqual(stub.requests, [])

    def test_wrong_method_is_405_in_the_envelope(self):
        for method, path in (("PUT", CREATE), ("GET", MATCH)):
            with self.subTest(method=method, path=path):
                stub = self.stub_upstream()

                response = self.call(method, path)

                self.assertEqual(response.status_code, 405)
                self.assertEqual(set(response.json()), {"message", "details"})
                self.assertEqual(stub.requests, [])


class StrictBodyTest(SdsRequestWriteTestCase):
    def test_unknown_misspelt_and_snake_case_fields_are_400(self):
        create = {"locationId": 12, "productName": "X"}
        for path, body, field in (
            (CREATE, {**create, "ean": "7340165034308"}, "ean"),
            (CREATE, {**create, "upc": "1"}, "upc"),
            (CREATE, {**create, "externalSystemId": "E"}, "externalSystemId"),
            (CREATE, {**create, "status": "new"}, "status"),
            (CREATE, {"locationId": 12, "productname": "X"}, "productname"),
            (CREATE, {"location_id": 12, "productName": "X"}, "location_id"),
            (CREATE, {**create, "product_code": "A"}, "product_code"),
            (CREATE, {**create, "supplierName": "A"}, "supplierName"),
            # First alphabetically, as sdsadmin.
            (CREATE, {**create, "zeta": 1, "Alpha": 1}, "Alpha"),
            (MATCH, {"sds_id": SDS_TOKEN}, "sds_id"),
            (
                MATCH,
                {"sdsId": SDS_TOKEN, "use_sds_data": True},
                "use_sds_data",
            ),
            (MATCH, {"sdsId": SDS_TOKEN, "useSDSData": True}, "useSDSData"),
            (MATCH, {"sdsId": SDS_TOKEN, "locationId": 12}, "locationId"),
        ):
            with self.subTest(path=path, body=body):
                stub = self.stub_upstream()

                response = self.post(path, body)

                self.assert_refused(response, stub, 400, {"field": field})

    def test_missing_and_wrongly_typed_fields_name_the_field(self):
        for path, body, field in (
            (CREATE, {}, "locationId"),
            (CREATE, None, "locationId"),
            (CREATE, {"productName": "X"}, "locationId"),
            (CREATE, {"locationId": 12}, "productName"),
            (CREATE, {"locationId": "12", "productName": "X"}, "locationId"),
            (CREATE, {"locationId": True, "productName": "X"}, "locationId"),
            (CREATE, {"locationId": 1.0, "productName": "X"}, "locationId"),
            (CREATE, {"locationId": None, "productName": "X"}, "locationId"),
            (CREATE, {"locationId": 12, "productName": 5}, "productName"),
            (CREATE, {"locationId": 12, "productName": None}, "productName"),
            (
                CREATE,
                {"locationId": 12, "productName": "X", "supplier": 1},
                "supplier",
            ),
            (
                CREATE,
                {"locationId": 12, "productName": "X", "language": ["no"]},
                "language",
            ),
            (MATCH, {}, "sdsId"),
            (MATCH, None, "sdsId"),
            (MATCH, {"useSdsData": True}, "sdsId"),
            (MATCH, {"sdsId": SDS_TOKEN, "useSdsData": "true"}, "useSdsData"),
            (MATCH, {"sdsId": SDS_TOKEN, "useSdsData": 1}, "useSdsData"),
        ):
            with self.subTest(path=path, body=body):
                stub = self.stub_upstream()

                response = self.post(path, body)

                self.assert_refused(response, stub, 400, {"field": field})

    def test_sds_id_that_is_not_a_token_is_400_naming_the_field(self):
        foreign = _token(SDS_ID, Fernet.generate_key())
        for value in (
            "abc",
            str(SDS_ID),
            "",
            " ",
            foreign,
            SDS_TOKEN[:-4],
            # Not a string: the raw integer is never accepted.
            SDS_ID,
            None,
            True,
            [SDS_TOKEN],
        ):
            with self.subTest(value=value):
                stub = self.stub_upstream()

                response = self.post(MATCH, {"sdsId": value})

                self.assert_refused(response, stub, 400, {"field": "sdsId"})
                self.assert_no_raw_sds_id(response)

    def test_body_that_is_not_an_object_is_400(self):
        for path, _ in CALLS:
            for content in (b"[]", b'"x"', b"7", b"null"):
                with self.subTest(path=path, content=content):
                    stub = self.stub_upstream()

                    response = self.post(
                        path,
                        content=content,
                        headers={"Content-Type": "application/json"},
                    )

                    self.assert_refused(response, stub, 400, {"field": "body"})

    def test_malformed_json_is_400_without_field(self):
        for path, _ in CALLS:
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.post(
                    path,
                    content=b'{"locationId": ',
                    headers={"Content-Type": "application/json"},
                )

                self.assert_refused(response, stub, 400, {})

    def test_body_over_the_cap_is_400(self):
        for path, body in CALLS:
            with self.subTest(path=path):
                stub = self.stub_upstream()

                with mock.patch.object(
                    settings, "INV_MGR_MAX_JSON_BODY_BYTES", 32
                ):
                    response = self.post(path, body)

                self.assert_refused(response, stub, 400, {"field": "body"})

    def test_declared_length_over_the_cap_is_400_before_reading(self):
        stub = self.stub_upstream()

        response = self.post(
            CREATE,
            content=b"{}",
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(
                    settings.INV_MGR_MAX_JSON_BODY_BYTES + 1
                ),
            },
        )

        self.assert_refused(response, stub, 400, {"field": "body"})


class PathTest(SdsRequestWriteTestCase):
    def test_non_integer_ids_are_404_without_upstream_call(self):
        for raw in ("abc", "1.5", "-1", "1e3", "1" * 20, SDS_TOKEN):
            path = f"sds-requests/{raw}/match"
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.post(path, MATCH_BODY)

                self.assert_refused(response, stub, 404, {})

    def test_bad_path_id_is_named_before_the_body(self):
        stub = self.stub_upstream()

        response = self.post("sds-requests/abc/match", {"typo": 1})

        self.assert_refused(response, stub, 404, {})

    def test_only_the_integer_goes_upstream(self):
        stub = self.stub_upstream(httpx.Response(200, json=MATCH_UPSTREAM))

        self.post("sds-requests/0042/match", MATCH_BODY)

        self.assertEqual(
            stub.requests[0].url.path,
            library.UPSTREAM_PATH + "sds-requests/42/match/",
        )


class ErrorRowsTest(SdsRequestWriteTestCase):
    def assert_error(self, path, body, upstream, status_code, public):
        upstream_status, upstream_body = upstream
        self.stub_upstream(httpx.Response(upstream_status, json=upstream_body))

        with self.assertNoLogs("app.exceptions.inv_mgr", "WARNING"):
            response = self.post(path, body)

        self.assertEqual(response.status_code, status_code)
        self.assertEqual(response.json(), public)
        self.assertNotIn(LEAK, response.text)
        self.assert_no_raw_sds_id(response)
        return response

    def test_request_not_open_is_409_with_the_state(self):
        for state, public_state in (
            ("matched", "matched"),
            ("closed", "closed"),
            ("pending", "pending"),
            ("archived", None),
            ("MATCHED", None),
            (None, None),
            (1, None),
            ({"x": 1}, None),
        ):
            with self.subTest(state=state):
                self.assert_error(
                    MATCH,
                    MATCH_BODY,
                    (
                        409,
                        _envelope(
                            "INV_MGR_API_SDS_REQUEST_NOT_OPEN", state=state
                        ),
                    ),
                    409,
                    {
                        "message": "SDS_REQUEST_NOT_OPEN",
                        "details": {"state": public_state},
                    },
                )

    def test_request_not_open_without_a_state_is_null(self):
        self.assert_error(
            MATCH,
            MATCH_BODY,
            (409, _envelope("INV_MGR_API_SDS_REQUEST_NOT_OPEN")),
            409,
            {"message": "SDS_REQUEST_NOT_OPEN", "details": {"state": None}},
        )

    def test_quota_exceeded_is_409_with_resets_at(self):
        for resets_at in ("2026-12-20T08:00:00Z", None):
            with self.subTest(resets_at=resets_at):
                self.assert_error(
                    MATCH,
                    MATCH_BODY,
                    (
                        403,
                        _envelope(
                            "MCP_ADD_SDS_LIMIT_EXCEEDED", resets_at=resets_at
                        ),
                    ),
                    409,
                    {
                        "message": "QUOTA_EXCEEDED",
                        "details": {"resetsAt": resets_at},
                    },
                )

    def test_html_in_a_text_field_names_the_field_and_the_reason(self):
        for upstream_field, public_field in (
            ("product_name", "productName"),
            ("supplier", "supplier"),
            ("product_code", "productCode"),
        ):
            with self.subTest(field=upstream_field):
                self.assert_error(
                    CREATE,
                    CREATE_BODY,
                    (
                        400,
                        _envelope(
                            "INV_MGR_API_INVALID_REQUEST",
                            field=upstream_field,
                            reason="html",
                        ),
                    ),
                    400,
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": public_field, "reason": "html"},
                    },
                )

    def test_an_unknown_reason_is_dropped(self):
        for reason in ("markup", "HTML", None, 1, ["html"], {"x": 1}):
            with self.subTest(reason=reason):
                self.assert_error(
                    CREATE,
                    CREATE_BODY,
                    (
                        400,
                        _envelope(
                            "INV_MGR_API_INVALID_REQUEST",
                            field="product_name",
                            reason=reason,
                        ),
                    ),
                    400,
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": "productName"},
                    },
                )

    def test_upstream_field_names_are_the_public_ones(self):
        for path, body, upstream_field, public_field in (
            (CREATE, CREATE_BODY, "location_id", "locationId"),
            (CREATE, CREATE_BODY, "product_name", "productName"),
            (CREATE, CREATE_BODY, "supplier", "supplier"),
            (CREATE, CREATE_BODY, "product_code", "productCode"),
            (CREATE, CREATE_BODY, "language", "language"),
            (CREATE, CREATE_BODY, "body", "body"),
            (MATCH, MATCH_BODY, "sds_id", "sdsId"),
            (MATCH, MATCH_BODY, "use_sds_data", "useSdsData"),
        ):
            with self.subTest(path=path, field=upstream_field):
                self.assert_error(
                    path,
                    body,
                    (
                        400,
                        _envelope(
                            "INV_MGR_API_INVALID_REQUEST",
                            field=upstream_field,
                        ),
                    ),
                    400,
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": public_field},
                    },
                )

    def test_existing_rows_cover_the_other_upstream_codes(self):
        create = (CREATE, CREATE_BODY)
        match = (MATCH, MATCH_BODY)
        for (path, body), upstream, status_code, public in (
            (
                create,
                (
                    400,
                    _envelope("SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS_REQUEST"),
                ),
                409,
                {"message": "PLAN_LIMIT_REACHED", "details": {}},
            ),
            (
                match,
                (400, _envelope("SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS")),
                409,
                {"message": "PLAN_LIMIT_REACHED", "details": {}},
            ),
            (
                match,
                (409, _envelope("INVENTORY_LOCATION_SDS_HAS_ALREADY")),
                409,
                {"message": "ALREADY_IN_LOCATION", "details": {}},
            ),
            (
                create,
                (403, _envelope("DEFAULT_NOT_PERMISSION")),
                403,
                {"message": "FORBIDDEN", "details": {}},
            ),
            (
                match,
                (403, _envelope("DEFAULT_NOT_PERMISSION")),
                403,
                {"message": "FORBIDDEN", "details": {}},
            ),
            (
                create,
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
                match,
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
                match,
                (403, _envelope("MCP_TRIAL_NOT_INCLUDED")),
                403,
                {"message": "PLAN_REQUIRED", "details": {}},
            ),
            (
                create,
                (
                    429,
                    _envelope(
                        "INV_MGR_API_RATE_LIMITED", limit="customer_minute"
                    ),
                ),
                429,
                {
                    "message": "RATE_LIMITED",
                    "details": {"limit": "customer_minute"},
                },
            ),
        ):
            with self.subTest(code=upstream[1]["error_code"], path=path):
                self.assert_error(path, body, upstream, status_code, public)

    def test_a_serializer_error_without_a_code_names_no_field(self):
        # A DRF field error has no error_code and sdsadmin's own field
        # names: never passed on.
        self.stub_upstream(
            httpx.Response(400, json={"supplier_name": ["Too long."]})
        )

        response = self.post(CREATE, CREATE_BODY)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"message": "INVALID_REQUEST", "details": {}}
        )

    def test_add_lock_busy_is_unavailable_with_retry_after(self):
        self.stub_upstream(
            httpx.Response(
                503,
                json=_envelope("MCP_ADD_SDS_BUSY"),
                headers={"Retry-After": "2"},
            )
        )

        response = self.post(MATCH, MATCH_BODY)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(), {"message": "UNAVAILABLE", "details": {}}
        )
        self.assertEqual(response.headers["Retry-After"], "2")


class NotFoundIdsTest(SdsRequestWriteTestCase):
    """`details.ids` holds only what the client sent: its own token for
    the SDS id, the integer for a location or request id."""

    def not_found(self, path, body, ids):
        self.stub_upstream(
            httpx.Response(
                404, json=_envelope("INV_MGR_API_NOT_FOUND", ids=ids)
            )
        )
        response = self.post(path, body)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["message"], "ID_NOT_FOUND")
        self.assert_no_raw_sds_id(response)
        return response.json()["details"]

    def test_create_names_the_location_only(self):
        for ids, expected in (
            ([12], {"ids": [12]}),
            ([13], {}),
            ([SDS_ID], {}),
            (["12"], {}),
            ([True], {}),
        ):
            with self.subTest(ids=ids):
                self.assertEqual(
                    self.not_found(CREATE, CREATE_BODY, ids), expected
                )

    def test_match_names_the_request_id_and_the_clients_token(self):
        for ids, expected in (
            ([REQUEST_ID], {"ids": [REQUEST_ID]}),
            ([SDS_ID], {"ids": [SDS_TOKEN]}),
            ([REQUEST_ID, SDS_ID], {"ids": [REQUEST_ID, SDS_TOKEN]}),
            ([12, 7], {}),
            ([str(SDS_ID)], {}),
            ([None], {}),
        ):
            with self.subTest(ids=ids):
                self.assertEqual(
                    self.not_found(MATCH, MATCH_BODY, ids), expected
                )

    def test_an_sds_id_equal_to_the_request_id_is_not_named(self):
        # Either could be meant: naming it would tell the client the SDS
        # integer.
        details = self.not_found(
            MATCH, {"sdsId": _token(REQUEST_ID)}, [REQUEST_ID]
        )

        self.assertEqual(details, {})

    def test_an_upstream_404_without_ids_has_empty_details(self):
        for body in (
            _envelope("INV_MGR_API_NOT_FOUND"),
            _envelope("DEFAULT_NOT_FOUND"),
        ):
            with self.subTest(body=body):
                self.stub_upstream(httpx.Response(404, json=body))

                response = self.post(MATCH, MATCH_BODY)

                self.assertEqual(
                    response.json(), {"message": "ID_NOT_FOUND", "details": {}}
                )


class FailedKeyGuardTest(SdsRequestWriteTestCase):
    ip = "198.51.100.94"

    def test_business_refusals_never_count_against_the_key(self):
        for number, (path, body, refusal) in enumerate(
            (
                (
                    CREATE,
                    CREATE_BODY,
                    httpx.Response(
                        400,
                        json=_envelope(
                            "SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS_REQUEST"
                        ),
                    ),
                ),
                (
                    CREATE,
                    CREATE_BODY,
                    httpx.Response(
                        403, json=_envelope("DEFAULT_NOT_PERMISSION")
                    ),
                ),
                (
                    MATCH,
                    MATCH_BODY,
                    httpx.Response(
                        409,
                        json=_envelope(
                            "INV_MGR_API_SDS_REQUEST_NOT_OPEN", state="matched"
                        ),
                    ),
                ),
                (
                    MATCH,
                    MATCH_BODY,
                    httpx.Response(
                        400,
                        json=_envelope(
                            "SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS"
                        ),
                    ),
                ),
                (
                    MATCH,
                    MATCH_BODY,
                    httpx.Response(
                        403, json=_envelope("MCP_ADD_SDS_LIMIT_EXCEEDED")
                    ),
                ),
                (
                    MATCH,
                    MATCH_BODY,
                    httpx.Response(
                        409,
                        json=_envelope("INVENTORY_LOCATION_SDS_HAS_ALREADY"),
                    ),
                ),
            )
        ):
            with self.subTest(path=path, refusal=number):
                self.ip = f"198.51.100.{100 + number}"
                stub = self.stub_upstream(
                    *[copy.copy(refusal) for _ in range(LIMIT + 1)],
                    httpx.Response(201, json=CREATED_UPSTREAM),
                )

                for _ in range(LIMIT + 1):
                    response = self.post(path, body)
                    self.assertNotIn(response.status_code, (401, 429))
                response = self.post(CREATE, CREATE_BODY)

                self.assertEqual(response.status_code, 201)
                self.assertEqual(len(stub.requests), LIMIT + 2)

    def test_a_refused_key_still_counts(self):
        stub = self.stub_upstream(
            *[
                httpx.Response(401, json=_envelope("INV_MGR_API_KEY_INVALID"))
                for _ in range(LIMIT)
            ]
        )

        for number in range(LIMIT):
            path, body = CALLS[number % 2]
            self.assertEqual(self.post(path, body).status_code, 401)
        response = self.post(MATCH, MATCH_BODY)

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.json()["details"], {"limit": "failed_key_ip"}
        )
        self.assertEqual(len(stub.requests), LIMIT)

    def test_auth_stage_plan_required_still_counts(self):
        stub = self.stub_upstream(
            *[
                httpx.Response(
                    403, json=_envelope("INV_MGR_API_SUBSCRIPTION_REQUIRED")
                )
                for _ in range(LIMIT)
            ]
        )

        for _ in range(LIMIT):
            self.post(CREATE, CREATE_BODY)
        response = self.post(MATCH, MATCH_BODY)

        self.assertEqual(response.status_code, 429)
        self.assertEqual(len(stub.requests), LIMIT)

    def test_demo_key_never_goes_upstream(self):
        for number, (path, body) in enumerate(CALLS):
            with self.subTest(path=path):
                stub = self.stub_upstream()
                with mock.patch.object(settings, "SDS_API_KEY", base.DEMO_KEY):
                    response = self.client.post(
                        f"/inv-mgr/v1/{path}",
                        json=body,
                        headers={
                            "X-Real-IP": f"192.0.2.{70 + number}",
                            "X-INV-MGR-API-KEY": base.DEMO_KEY,
                        },
                    )

                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["message"], "KEY_INVALID")
                self.assertEqual(stub.requests, [])


OPERATIONS = {
    ("/inv-mgr/v1/sds-requests", "post"): "201",
    ("/inv-mgr/v1/sds-requests/{id}/match", "post"): "200",
}


class OpenAPITest(SdsRequestWriteTestCase):
    def schema(self):
        return self.client.get("/openapi.json").json()

    def test_operations_document_status_errors_and_examples(self):
        paths = self.schema()["paths"]

        for (path, method), success in OPERATIONS.items():
            with self.subTest(path=path):
                operation = paths[path][method]
                # Only the create may have been done when the gateway
                # stops waiting: 504 UPSTREAM_TIMEOUT.
                timeout = {"504"} if success == "201" else set()
                self.assertEqual(
                    set(operation["responses"]),
                    {success, "400", "401", "403", "404", "409", "429", "503"}
                    | timeout,
                )
                self.assertTrue(operation["summary"])
                self.assertEqual(operation["tags"], ["INV MGR API"])
                self.assertEqual(operation["security"], [{"InvMgrApiKey": []}])
                example = operation["responses"][success]["content"][
                    "application/json"
                ]["example"]
                self.assertNotIn(str(SDS_ID), str(example))
                body = operation["requestBody"]["content"]["application/json"]
                self.assertIs(body["schema"]["additionalProperties"], False)

    def test_success_examples_keep_null_fields_and_opaque_ids(self):
        paths = self.schema()["paths"]

        created = paths["/inv-mgr/v1/sds-requests"]["post"]["responses"][
            "201"
        ]["content"]["application/json"]["example"]
        self.assertEqual(set(created), set(CREATED_PUBLIC))
        self.assertIsNone(created["status"])
        matched = paths["/inv-mgr/v1/sds-requests/{id}/match"]["post"][
            "responses"
        ]["200"]["content"]["application/json"]["example"]
        self.assertEqual(
            set(matched), {"sdsRequestId", "sdsRequestStatus", "product"}
        )
        product = matched["product"]
        self.assertEqual(product["id"], matched["sdsRequestId"])
        self.assertEqual(
            set(product), set(PRODUCT_PUBLIC) | {"sdsId", "newerSdsId"}
        )
        self.assertFalse(product["sdsId"].isdigit())
        self.assertIn("newerSdsId", product)
        self.assertIsNone(product["newerSdsId"])

    def test_request_bodies_and_path_id(self):
        paths = self.schema()["paths"]

        def body(path):
            request_body = paths[path]["post"]["requestBody"]
            return request_body["content"]["application/json"]

        create = body("/inv-mgr/v1/sds-requests")
        self.assertEqual(set(create["schema"]["properties"]), set(CREATE_BODY))
        self.assertEqual(
            set(create["schema"]["required"]), {"locationId", "productName"}
        )
        self.assertEqual(set(create["example"]), set(CREATE_BODY))
        match = body("/inv-mgr/v1/sds-requests/{id}/match")
        properties = match["schema"]["properties"]
        self.assertEqual(set(properties), {"sdsId", "useSdsData"})
        self.assertEqual(match["schema"]["required"], ["sdsId"])
        self.assertEqual(properties["sdsId"]["type"], "string")
        self.assertEqual(properties["useSdsData"]["type"], "boolean")
        self.assertFalse(match["example"]["sdsId"].isdigit())
        (param,) = paths["/inv-mgr/v1/sds-requests/{id}/match"]["post"][
            "parameters"
        ]
        self.assertEqual(param["name"], "id")
        self.assertEqual(param["schema"]["type"], "integer")
        self.assertNotIn(
            "parameters", paths["/inv-mgr/v1/sds-requests"]["post"]
        )

    def test_descriptions_state_the_contract(self):
        paths = self.schema()["paths"]
        create = paths["/inv-mgr/v1/sds-requests"]["post"]["description"]
        for phrase in (
            "product_list:write",
            "access to the location",
            "admin role",
            "one e-mail per request",
            "exactly as for a request made in the Inventory Manager app",
            "the same request sent twice makes two requests",
            "`ean` and `upc` cannot be set here",
            "may not contain `<` or `>`",
            "PLAN_LIMIT_REACHED",
        ):
            self.assertIn(phrase, create)
        match = paths["/inv-mgr/v1/sds-requests/{id}/match"]["post"][
            "description"
        ]
        for phrase in (
            "`product_list:write` and `product:write`",
            "30-day add quota",
            "only when the SDS is new to the company's library",
            "same id",
            "`GET /sds-requests/{id}` is 404",
            "`GET /products`",
            "ALREADY_IN_LOCATION",
            "SDS_REQUEST_NOT_OPEN",
            "details.state",
            "QUOTA_EXCEEDED",
        ):
            self.assertIn(phrase, match)
        conflicts = paths["/inv-mgr/v1/sds-requests/{id}/match"]["post"][
            "responses"
        ]["409"]["description"]
        for code in (
            "SDS_REQUEST_NOT_OPEN",
            "ALREADY_IN_LOCATION",
            "QUOTA_EXCEEDED",
            "PLAN_LIMIT_REACHED",
            "`matched`",
            "`closed`",
            "`pending`",
        ):
            self.assertIn(code, conflicts)
        bad_request = paths["/inv-mgr/v1/sds-requests"]["post"]["responses"][
            "400"
        ]["description"]
        self.assertIn("`html`", bad_request)
