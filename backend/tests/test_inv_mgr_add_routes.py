"""Contract tests of the INV MGR API routes of slice 3b, part 1
(DIMA-11408): POST /products/by-sds-id and POST
/products/{id}/use-newer-sds|dismiss-newer-sds.

Upstream requests, answers and error codes are those of the plan section
"sdsadmin responses (slice 3b, part 1)" and sdsadmin's
inv_mgr_api/write_views.py. sdsadmin is an httpx MockTransport, as in
test_inv_mgr_routes. Public SDS ids are opaque tokens: only the decrypted
integer goes upstream, and no raw SDS integer ever comes back.
"""

import copy
from unittest import mock

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base
from tests import test_inv_mgr_library_routes as library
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
NEWER_SDS_ID = 391204
PRODUCT_UPSTREAM = copy.deepcopy(writes.PRODUCT_UPSTREAM)
PRODUCT_PUBLIC = copy.deepcopy(writes.PRODUCT_PUBLIC)
# The answer of use-newer: a new product on the newer SDS, none newer.
SWITCHED_UPSTREAM = {
    **PRODUCT_UPSTREAM,
    "id": 5502,
    "sds_id": NEWER_SDS_ID,
    "has_newer_version": False,
    "newer_sds_id": None,
    "newer_revision_date": None,
}


def _token(number, key=None):
    return encrypt_number(number, key or settings.SECRET_KEY).decode()


SDS_TOKEN = _token(SDS_ID)
NEWER_TOKEN = _token(NEWER_SDS_ID)

# (public path, public body, upstream path, upstream body, upstream
# status, upstream answer)
ROUTES = (
    (
        "products/by-sds-id",
        {"sdsId": SDS_TOKEN, "locationId": 12},
        "products/by-sds-id/",
        {"sds_id": SDS_ID, "location_id": 12},
        201,
        PRODUCT_UPSTREAM,
    ),
    (
        "products/5501/use-newer-sds",
        {"newerSdsId": NEWER_TOKEN},
        "products/5501/use-newer-sds/",
        {"newer_sds_id": NEWER_SDS_ID},
        200,
        SWITCHED_UPSTREAM,
    ),
    (
        "products/5501/dismiss-newer-sds",
        {"newerSdsId": NEWER_TOKEN},
        "products/5501/dismiss-newer-sds/",
        {"newer_sds_id": NEWER_SDS_ID},
        200,
        {
            **PRODUCT_UPSTREAM,
            "has_newer_version": False,
            "newer_sds_id": None,
            "newer_revision_date": None,
        },
    ),
)
CALLS = tuple((route[0], route[1]) for route in ROUTES)
# (path, the SDS id field of its body)
SDS_FIELDS = (
    ("products/by-sds-id", "sdsId"),
    ("products/5501/use-newer-sds", "newerSdsId"),
    ("products/5501/dismiss-newer-sds", "newerSdsId"),
)
RAW_SDS_IDS = (str(SDS_ID), str(NEWER_SDS_ID))


def _body(path, field, value):
    body = {field: value}
    if path == "products/by-sds-id":
        body["locationId"] = 12
    return body


class AddRouteTestCase(writes.WriteRouteTestCase):
    def post(self, path, body=None, **kwargs):
        if body is not None:
            kwargs["json"] = body
        return self.call("POST", path, **kwargs)

    def assert_no_raw_sds_id(self, response):
        for raw in RAW_SDS_IDS:
            self.assertNotIn(raw, response.text)


class EachRouteTest(AddRouteTestCase):
    def test_upstream_call_and_public_answer(self):
        for path, body, up_path, up_body, up_status, answer in ROUTES:
            with self.subTest(path=path):
                stub = self.stub_upstream(
                    httpx.Response(up_status, json=answer)
                )

                response = self.post(path, body)

                self.assertEqual(response.status_code, up_status)
                (upstream,) = stub.requests
                self.assert_upstream(upstream, "POST", up_path)
                self.assertEqual(_sent(upstream), up_body)
                self.assertEqual(
                    upstream.headers["Content-Type"], "application/json"
                )
                public = response.json()
                self.assertEqual(public["id"], answer["id"])
                self.assertEqual(_sds_id(public["sdsId"]), answer["sds_id"])
                if answer["newer_sds_id"] is None:
                    self.assertIsNone(public["newerSdsId"])
                else:
                    self.assertEqual(
                        _sds_id(public["newerSdsId"]), answer["newer_sds_id"]
                    )
                self.assert_no_raw_sds_id(response)

    def test_by_sds_id_answers_201_or_200_as_upstream(self):
        for up_status in (201, 200):
            with self.subTest(status=up_status):
                self.stub_upstream(
                    httpx.Response(up_status, json=PRODUCT_UPSTREAM)
                )

                response = self.post(
                    "products/by-sds-id",
                    {"sdsId": SDS_TOKEN, "locationId": 12},
                )

                self.assertEqual(response.status_code, up_status)
                answer = response.json()
                answer.pop("sdsId")
                answer.pop("newerSdsId")
                self.assertEqual(answer, PRODUCT_PUBLIC)

    def test_use_newer_answers_the_new_product(self):
        self.stub_upstream(httpx.Response(200, json=SWITCHED_UPSTREAM))

        response = self.post(
            "products/5501/use-newer-sds", {"newerSdsId": NEWER_TOKEN}
        )

        self.assertEqual(response.json()["id"], 5502)
        self.assertFalse(response.json()["hasNewerVersion"])

    def test_any_token_of_the_same_sds_is_accepted(self):
        # Tokens differ on every response; each decrypts to the id.
        for token in (_token(SDS_ID), _token(SDS_ID)):
            with self.subTest(token=token):
                stub = self.stub_upstream(
                    httpx.Response(201, json=PRODUCT_UPSTREAM)
                )

                self.post(
                    "products/by-sds-id", {"sdsId": token, "locationId": 3}
                )

                self.assertEqual(
                    _sent(stub.requests[0]),
                    {"sds_id": SDS_ID, "location_id": 3},
                )

    def test_trailing_slash_is_served_not_redirected(self):
        for path, body, up_path, _, up_status, answer in ROUTES:
            with self.subTest(path=path):
                stub = self.stub_upstream(
                    httpx.Response(up_status, json=answer)
                )

                response = self.client.post(
                    f"/inv-mgr/v1/{path}/",
                    json=body,
                    headers={"X-Real-IP": self.ip, **library.KEY_HEADER},
                    follow_redirects=False,
                )

                self.assertEqual(response.status_code, up_status)
                self.assertEqual(
                    stub.requests[0].url.path, library.UPSTREAM_PATH + up_path
                )


class OpaqueSdsIdInputTest(AddRouteTestCase):
    def test_a_value_that_is_not_a_token_is_400_naming_the_field(self):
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
            for path, field in SDS_FIELDS:
                with self.subTest(path=path, value=value):
                    stub = self.stub_upstream()

                    response = self.post(path, _body(path, field, value))

                    self.assert_refused(response, stub, 400, {"field": field})
                    self.assert_no_raw_sds_id(response)


class StrictBodyTest(AddRouteTestCase):
    def test_unknown_fields_are_400_naming_the_field(self):
        for path, body, field in (
            (
                "products/by-sds-id",
                {"sdsId": SDS_TOKEN, "locationId": 1, "amount": 2},
                "amount",
            ),
            ("products/by-sds-id", {"sds_id": SDS_TOKEN}, "sds_id"),
            (
                "products/5501/dismiss-newer-sds",
                {"newerSdsId": NEWER_TOKEN, "reason": "other"},
                "reason",
            ),
            (
                "products/5501/use-newer-sds",
                {"newerSdsId": NEWER_TOKEN, "applyToAllLocations": "true"},
                "applyToAllLocations",
            ),
            (
                "products/5501/use-newer-sds",
                {"newer_sds_id": NEWER_SDS_ID},
                "newer_sds_id",
            ),
        ):
            with self.subTest(path=path, body=body):
                stub = self.stub_upstream()

                response = self.post(path, body)

                self.assert_refused(response, stub, 400, {"field": field})

    def test_missing_and_wrongly_typed_fields_name_the_field(self):
        for path, body, field in (
            ("products/by-sds-id", {}, "sdsId"),
            ("products/by-sds-id", {"locationId": 12}, "sdsId"),
            ("products/by-sds-id", {"sdsId": SDS_TOKEN}, "locationId"),
            (
                "products/by-sds-id",
                {"sdsId": SDS_TOKEN, "locationId": "12"},
                "locationId",
            ),
            (
                "products/by-sds-id",
                {"sdsId": SDS_TOKEN, "locationId": None},
                "locationId",
            ),
            (
                "products/by-sds-id",
                {"sdsId": SDS_TOKEN, "locationId": 1.0},
                "locationId",
            ),
            ("products/5501/use-newer-sds", {}, "newerSdsId"),
            ("products/5501/dismiss-newer-sds", None, "newerSdsId"),
        ):
            with self.subTest(path=path, body=body):
                stub = self.stub_upstream()

                response = self.post(path, body)

                self.assert_refused(response, stub, 400, {"field": field})

    def test_location_id_values_are_left_to_upstream(self):
        stub = self.stub_upstream(httpx.Response(201, json=PRODUCT_UPSTREAM))

        self.post("products/by-sds-id", {"sdsId": SDS_TOKEN, "locationId": 0})

        self.assertEqual(
            _sent(stub.requests[0]), {"sds_id": SDS_ID, "location_id": 0}
        )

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
                    content=b'{"sdsId": ',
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


class PathTest(AddRouteTestCase):
    def test_non_integer_ids_are_404_without_upstream_call(self):
        for raw in ("abc", "1.5", "-1", "1e3", "1" * 20, "by-sds-id"):
            for action in ("use-newer-sds", "dismiss-newer-sds"):
                path = f"products/{raw}/{action}"
                with self.subTest(path=path):
                    stub = self.stub_upstream()

                    response = self.post(path, {"newerSdsId": NEWER_TOKEN})

                    self.assert_refused(response, stub, 404, {})

    def test_only_the_integer_goes_upstream(self):
        stub = self.stub_upstream(httpx.Response(200, json=PRODUCT_UPSTREAM))

        self.post("products/0042/dismiss-newer-sds", {"newerSdsId": SDS_TOKEN})

        self.assertEqual(
            stub.requests[0].url.path,
            library.UPSTREAM_PATH + "products/42/dismiss-newer-sds/",
        )

    def test_by_sds_id_is_not_taken_for_a_product_id(self):
        # POST is the add route; PATCH on the same path is the product
        # edit with a non-integer id: 404, no upstream call.
        stub = self.stub_upstream(httpx.Response(201, json=PRODUCT_UPSTREAM))

        response = self.post(
            "products/by-sds-id", {"sdsId": SDS_TOKEN, "locationId": 12}
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            stub.requests[0].url.path,
            library.UPSTREAM_PATH + "products/by-sds-id/",
        )
        stub = self.stub_upstream()
        response = self.call(
            "PATCH", "products/by-sds-id", json={"productName": "X"}
        )
        self.assert_refused(response, stub, 404, {})

    def test_key_is_checked_before_the_id_and_the_body(self):
        for path in (
            "products/abc/use-newer-sds",
            "products/by-sds-id",
        ):
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.client.post(
                    f"/inv-mgr/v1/{path}",
                    json={"sdsId": "abc"},
                    headers={"X-Real-IP": self.ip},
                )

                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["message"], "KEY_MISSING")
                self.assertEqual(stub.requests, [])


class AddErrorRowsTest(AddRouteTestCase):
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

    def test_quota_exceeded_is_409_with_resets_at(self):
        for resets_at in ("2026-12-20T08:00:00Z", None):
            with self.subTest(resets_at=resets_at):
                self.assert_error(
                    "products/by-sds-id",
                    {"sdsId": SDS_TOKEN, "locationId": 12},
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

    def test_candidate_changed_sends_the_current_one_as_a_token(self):
        for path in (
            "products/5501/use-newer-sds",
            "products/5501/dismiss-newer-sds",
        ):
            with self.subTest(path=path):
                self.stub_upstream(
                    httpx.Response(
                        409,
                        json=_envelope(
                            "INV_MGR_API_CANDIDATE_CHANGED",
                            newer_sds_id=NEWER_SDS_ID,
                        ),
                    )
                )

                response = self.post(path, {"newerSdsId": SDS_TOKEN})

                self.assertEqual(response.status_code, 409)
                answer = response.json()
                self.assertEqual(answer["message"], "CANDIDATE_CHANGED")
                self.assertEqual(set(answer["details"]), {"newerSdsId"})
                token = answer["details"]["newerSdsId"]
                self.assertIsInstance(token, str)
                self.assertEqual(_sds_id(token), NEWER_SDS_ID)
                self.assert_no_raw_sds_id(response)

    def test_candidate_changed_without_a_candidate_is_null(self):
        for value in (None, "391204", True, -1, 0):
            with self.subTest(value=value):
                self.assert_error(
                    "products/5501/dismiss-newer-sds",
                    {"newerSdsId": NEWER_TOKEN},
                    (
                        409,
                        _envelope(
                            "INV_MGR_API_CANDIDATE_CHANGED",
                            newer_sds_id=value,
                        ),
                    ),
                    409,
                    {
                        "message": "CANDIDATE_CHANGED",
                        "details": {"newerSdsId": None},
                    },
                )

    def test_newer_version_not_in_plan_is_plan_required(self):
        for path in (
            "products/5501/use-newer-sds",
            "products/5501/dismiss-newer-sds",
        ):
            with self.subTest(path=path):
                self.assert_error(
                    path,
                    {"newerSdsId": NEWER_TOKEN},
                    (403, _envelope("INVENTORY_NEWER_VERSION_NOT_IN_PLAN")),
                    403,
                    {"message": "PLAN_REQUIRED", "details": {}},
                )

    def test_existing_rows_cover_the_other_upstream_codes(self):
        add = ("products/by-sds-id", {"sdsId": SDS_TOKEN, "locationId": 12})
        use = ("products/5501/use-newer-sds", {"newerSdsId": NEWER_TOKEN})
        dismiss = (
            "products/5501/dismiss-newer-sds",
            {"newerSdsId": NEWER_TOKEN},
        )
        for (path, body), upstream, status_code, public in (
            (
                add,
                (400, _envelope("SUBSCRIPTION_PLAN_CANNOT_ADD_MORE_SDS")),
                409,
                {"message": "PLAN_LIMIT_REACHED", "details": {}},
            ),
            (
                add,
                (409, _envelope("INVENTORY_LOCATION_SDS_HAS_ALREADY")),
                409,
                {"message": "ALREADY_IN_LOCATION", "details": {}},
            ),
            (
                add,
                (403, _envelope("DEFAULT_NOT_PERMISSION")),
                403,
                {"message": "FORBIDDEN", "details": {}},
            ),
            (
                add,
                (400, _envelope("INVENTORY_SDS_PDF_NOT_FOUND")),
                404,
                {"message": "ID_NOT_FOUND", "details": {}},
            ),
            (
                add,
                (
                    400,
                    _envelope("INV_MGR_API_INVALID_REQUEST", field="sds_id"),
                ),
                400,
                {"message": "INVALID_REQUEST", "details": {"field": "sdsId"}},
            ),
            (
                add,
                (
                    400,
                    _envelope(
                        "INV_MGR_API_INVALID_REQUEST", field="location_id"
                    ),
                ),
                400,
                {
                    "message": "INVALID_REQUEST",
                    "details": {"field": "locationId"},
                },
            ),
            (
                use,
                (400, _envelope("INVENTORY_SUBSTANCE_CANNOT_ACCESS_ARCHIVED")),
                409,
                {"message": "PRODUCT_ARCHIVED", "details": {}},
            ),
            (
                use,
                (403, _envelope("DEFAULT_NOT_PERMISSION")),
                403,
                {"message": "FORBIDDEN", "details": {}},
            ),
            (
                dismiss,
                (
                    400,
                    _envelope(
                        "INV_MGR_API_INVALID_REQUEST", field="newer_sds_id"
                    ),
                ),
                400,
                {
                    "message": "INVALID_REQUEST",
                    "details": {"field": "newerSdsId"},
                },
            ),
            (
                dismiss,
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
                dismiss,
                (403, _envelope("MCP_TRIAL_NOT_INCLUDED")),
                403,
                {"message": "PLAN_REQUIRED", "details": {}},
            ),
            (
                add,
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

    def test_add_lock_busy_is_unavailable_with_retry_after(self):
        self.stub_upstream(
            httpx.Response(
                503,
                json=_envelope("MCP_ADD_SDS_BUSY"),
                headers={"Retry-After": "2"},
            )
        )

        response = self.post(
            "products/by-sds-id", {"sdsId": SDS_TOKEN, "locationId": 12}
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(), {"message": "UNAVAILABLE", "details": {}}
        )
        self.assertEqual(response.headers["Retry-After"], "2")


class NotFoundIdsTest(AddRouteTestCase):
    """`details.ids` holds what the client sent: its own token for the
    SDS id, the integer for a location or product id. Nothing else."""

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

    def test_unknown_sds_returns_the_clients_token(self):
        details = self.not_found(
            "products/by-sds-id",
            {"sdsId": SDS_TOKEN, "locationId": 12},
            [SDS_ID],
        )

        self.assertEqual(details, {"ids": [SDS_TOKEN]})

    def test_unknown_location_returns_the_integer(self):
        details = self.not_found(
            "products/by-sds-id",
            {"sdsId": SDS_TOKEN, "locationId": 12},
            [12],
        )

        self.assertEqual(details, {"ids": [12]})

    def test_an_id_the_gateway_did_not_send_is_dropped(self):
        for ids in ([NEWER_SDS_ID], [str(SDS_ID)], [True], [None]):
            with self.subTest(ids=ids):
                details = self.not_found(
                    "products/by-sds-id",
                    {"sdsId": SDS_TOKEN, "locationId": 12},
                    ids,
                )

                self.assertEqual(details, {})

    def test_an_sds_id_equal_to_the_location_id_is_not_named(self):
        # Either kind could be meant: naming one would tell the client
        # the SDS integer.
        token = _token(12)
        details = self.not_found(
            "products/by-sds-id", {"sdsId": token, "locationId": 12}, [12]
        )

        self.assertEqual(details, {})

    def test_product_routes_return_the_product_id_and_the_token(self):
        # Second review, L1: the newer SDS id comes back as the client's
        # own token, as on by-sds-id; nothing else the gateway sent.
        for action in ("use-newer-sds", "dismiss-newer-sds"):
            path = f"products/5501/{action}"
            for ids, expected in (
                ([5501], {"ids": [5501]}),
                ([NEWER_SDS_ID], {"ids": [NEWER_TOKEN]}),
                ([5501, NEWER_SDS_ID], {"ids": [5501, NEWER_TOKEN]}),
                ([SDS_ID, 7], {}),
            ):
                with self.subTest(path=path, ids=ids):
                    details = self.not_found(
                        path, {"newerSdsId": NEWER_TOKEN}, ids
                    )

                    self.assertEqual(details, expected)

    def test_newer_sds_id_equal_to_the_product_id_is_not_named(self):
        # Second review, L1: the SDS integer equals the product id, so a
        # 404 naming it could mean either; naming it would tell the client
        # the SDS integer.
        for action in ("use-newer-sds", "dismiss-newer-sds"):
            with self.subTest(action=action):
                details = self.not_found(
                    f"products/5501/{action}",
                    {"newerSdsId": _token(5501)},
                    [5501],
                )

                self.assertEqual(details, {})


class AddFailedKeyGuardTest(AddRouteTestCase):
    ip = "198.51.100.88"

    def test_plan_without_newer_versions_is_not_a_refused_key(self):
        # PLAN_REQUIRED at the key check counts; this one is raised after
        # upstream accepted the key, so the key is never locked out.
        limit = int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])
        refusals = [
            httpx.Response(
                403, json=_envelope("INVENTORY_NEWER_VERSION_NOT_IN_PLAN")
            )
            for _ in range(limit + 1)
        ]
        stub = self.stub_upstream(
            *refusals, httpx.Response(200, json=PRODUCT_UPSTREAM)
        )

        for _ in range(limit + 1):
            response = self.post(
                "products/5501/dismiss-newer-sds", {"newerSdsId": NEWER_TOKEN}
            )
            self.assertEqual(response.status_code, 403)
        response = self.call("PATCH", "products/5501", json={"sku": "S"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(stub.requests), limit + 2)

    def test_auth_stage_plan_required_still_counts(self):
        limit = int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])
        stub = self.stub_upstream(
            *[
                httpx.Response(
                    403, json=_envelope("INV_MGR_API_SUBSCRIPTION_REQUIRED")
                )
                for _ in range(limit)
            ]
        )

        for _ in range(limit):
            self.post(
                "products/5501/use-newer-sds", {"newerSdsId": NEWER_TOKEN}
            )
        response = self.post(
            "products/by-sds-id", {"sdsId": SDS_TOKEN, "locationId": 12}
        )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(len(stub.requests), limit)


ADD_OPERATIONS = {
    ("/inv-mgr/v1/products/by-sds-id", "post"): {"201", "200"},
    ("/inv-mgr/v1/products/{id}/use-newer-sds", "post"): {"200"},
    ("/inv-mgr/v1/products/{id}/dismiss-newer-sds", "post"): {"200"},
}


class AddOpenAPITest(AddRouteTestCase):
    def schema(self):
        return self.client.get("/openapi.json").json()

    def test_operations_document_status_errors_and_examples(self):
        paths = self.schema()["paths"]

        for (path, method), success in ADD_OPERATIONS.items():
            with self.subTest(path=path):
                operation = paths[path][method]
                expected = {"400", "401", "403", "404", "409", "429", "503"}
                self.assertEqual(
                    set(operation["responses"]), expected | success
                )
                self.assertTrue(operation["summary"])
                self.assertIn("product:write", operation["description"])
                for code in success:
                    content = operation["responses"][code]["content"]
                    example = content["application/json"]["example"]
                    self.assertEqual(
                        set(example),
                        set(PRODUCT_PUBLIC) | {"sdsId", "newerSdsId"},
                    )
                    # Opaque ids, and null fields kept.
                    self.assertFalse(str(example["sdsId"]).isdigit())
                    self.assertIn("upc", example)
                body = operation["requestBody"]["content"]["application/json"]
                self.assertIs(body["schema"]["additionalProperties"], False)
                for name, value in body["example"].items():
                    if name.endswith("dsId"):
                        self.assertFalse(value.isdigit())

    def test_request_bodies_and_path_ids(self):
        paths = self.schema()["paths"]

        def body_schema(path):
            body = paths[path]["post"]["requestBody"]
            return body["content"]["application/json"]["schema"]

        add = body_schema("/inv-mgr/v1/products/by-sds-id")
        self.assertEqual(set(add["properties"]), {"sdsId", "locationId"})
        self.assertEqual(set(add["required"]), {"sdsId", "locationId"})
        self.assertEqual(add["properties"]["sdsId"]["type"], "string")
        self.assertEqual(add["properties"]["locationId"]["type"], "integer")
        self.assertNotIn("parameters", paths["/inv-mgr/v1/products/by-sds-id"])
        for action in ("use-newer-sds", "dismiss-newer-sds"):
            path = f"/inv-mgr/v1/products/{{id}}/{action}"
            with self.subTest(path=path):
                newer = body_schema(path)
                expected = {"newerSdsId"}
                if action == "use-newer-sds":
                    expected.update({"applyToAllLocations", "copyAttachmentsList", "copyEditedInfo",
                                     "copyInfoMessage", "copyNfpaAndHmisValue"})
                self.assertEqual(set(newer["properties"]), expected)
                self.assertEqual(newer["required"], ["newerSdsId"])
                self.assertEqual(
                    newer["properties"]["newerSdsId"]["type"], "string"
                )
                (param,) = paths[path]["post"]["parameters"]
                self.assertEqual(param["name"], "id")
                self.assertEqual(param["schema"]["type"], "integer")

    def test_descriptions_state_the_contract(self):
        paths = self.schema()["paths"]

        def text(path):
            return paths[f"/inv-mgr/v1/{path}"]["post"]["description"]

        add = text("products/by-sds-id")
        for phrase in (
            "201",
            "200",
            "nothing is counted",
            "30-day add quota",
            "MCP API",
            "without counting again",
            "QUOTA_EXCEEDED",
            "resetsAt",
            "Inventory Manager app",
        ):
            self.assertIn(phrase, add)
        use = text("products/{id}/use-newer-sds")
        self.assertIn("new `id`", use)
        self.assertIn("archived", use)
        for path in (
            "products/{id}/use-newer-sds",
            "products/{id}/dismiss-newer-sds",
        ):
            self.assertIn("CANDIDATE_CHANGED", text(path))
            self.assertIn("GET /products", text(path))
        self.assertIn(
            "every copy of this SDS", text("products/{id}/dismiss-newer-sds")
        )
        conflicts = paths["/inv-mgr/v1/products/by-sds-id"]["post"][
            "responses"
        ]["409"]["description"]
        self.assertIn("resetsAt", conflicts)
