"""Third review fixes of the INV MGR API gateway (DIMA-11408, 2026-12-12).

1. A timed-out write that a second call would do twice (POST
   sds-requests, POST product-lists) answers 504 UPSTREAM_TIMEOUT
   (outcome unknown), not 503 UNAVAILABLE.
2. The restricted-list-hit, match, SDS request and audit entry answers
   never coerce a value of the wrong type.
3. The heavy routes document one shared limit.
4. Error `details` pass only values of the documented type.

sdsadmin is an httpx MockTransport, as in test_inv_mgr_routes.
"""

import copy

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base
from tests import test_inv_mgr_compliance_audit_routes as audit
from tests import test_inv_mgr_list_routes as lists
from tests import test_inv_mgr_product_list_upload_routes as product_lists
from tests import test_inv_mgr_sds_request_write_routes as requests
from tests import test_inv_mgr_upload_routes as upload
from tests import test_inv_mgr_write_routes as writes

import httpx  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.exceptions.inv_mgr import error_from_upstream  # noqa: E402

# isort: on

_envelope = base._envelope
_page = lists._page
LIMIT = int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])
SDS_TOKEN = requests.SDS_TOKEN
TIMEOUT_ANSWER = {"message": "UPSTREAM_TIMEOUT", "details": {}}
UNAVAILABLE_ANSWER = {"message": "UNAVAILABLE", "details": {}}

# The two writes a second call would do twice: (path, body, success
# status, upstream success answer).
NOT_REPEATABLE = (
    (
        requests.CREATE,
        requests.CREATE_BODY,
        201,
        requests.CREATED_UPSTREAM,
    ),
    (
        product_lists.UPLOAD,
        product_lists.BODY,
        202,
        product_lists.CREATED_UPSTREAM,
    ),
)
# Every other write: (method, path, body). Safe to repeat, so a read
# timeout stays 503 UNAVAILABLE.
REPEATABLE = (
    ("POST", "locations", {"name": "Room 2"}),
    ("PATCH", "locations/12", {"name": "Room 2"}),
    ("PATCH", "products/5501", {"sku": "SKU-1"}),
    ("POST", "products/5501/move", {"locationId": 14}),
    ("POST", "products/5501/copy", {"locationId": 14}),
    ("POST", "products/5501/archive", {}),
    ("POST", "products/5501/restore", {}),
    ("POST", "products/by-sds-id", {"sdsId": SDS_TOKEN, "locationId": 12}),
    ("POST", "products/5501/use-newer-sds", {"newerSdsId": SDS_TOKEN}),
    ("POST", "products/5501/dismiss-newer-sds", {"newerSdsId": SDS_TOKEN}),
    ("POST", requests.MATCH, requests.MATCH_BODY),
)


class OutcomeUnknownTest(writes.WriteRouteTestCase):
    ip = "198.51.100.170"

    def setUp(self):
        super().setUp()
        # POST product-lists proves a key not seen working with `GET me/`
        # first; the test key has worked.
        upload.remember_good_key()

    def post(self, path, body, headers=None):
        return self.call("POST", path, json=body, headers=headers)

    def test_read_timeout_is_upstream_timeout_on_both_routes(self):
        for path, body, _, _ in NOT_REPEATABLE:
            with self.subTest(path=path):
                stub = self.stub_upstream(httpx.ReadTimeout("slow"))

                response = self.post(path, body)

                self.assertEqual(response.status_code, 504)
                self.assertEqual(response.json(), TIMEOUT_ANSWER)
                self.assertEqual(len(stub.requests), 1)

    def test_nothing_sent_and_upstream_errors_stay_unavailable(self):
        for path, body, _, _ in NOT_REPEATABLE:
            for failure in (
                # The request never reached upstream whole.
                httpx.ConnectTimeout("down"),
                httpx.PoolTimeout("busy"),
                httpx.WriteTimeout("stuck"),
                httpx.ConnectError("refused"),
                # An upstream 5xx: as before.
                httpx.Response(500, json={"detail": "boom"}),
                httpx.Response(502, content=b"bad gateway"),
            ):
                name = getattr(failure, "status_code", type(failure).__name__)
                with self.subTest(path=path, failure=name):
                    self.stub_upstream(failure)

                    response = self.post(path, body)

                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.json(), UNAVAILABLE_ANSWER)

    def test_repeatable_writes_keep_unavailable_on_a_read_timeout(self):
        for method, path, body in REPEATABLE:
            with self.subTest(method=method, path=path):
                self.stub_upstream(httpx.ReadTimeout("slow"))

                response = self.call(method, path, json=body)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), UNAVAILABLE_ANSWER)

    def test_timeouts_never_count_against_the_key(self):
        for number, (path, body, success, answer) in enumerate(NOT_REPEATABLE):
            with self.subTest(path=path):
                headers = {
                    "X-Real-IP": f"198.51.100.{180 + number}",
                    "X-INV-MGR-API-KEY": f"never-proven-key-{number}",
                }
                # POST product-lists proves this key with `GET me/` before
                # the body: that read times out (503), then the proof
                # passes and the upload goes up.
                proof = path == product_lists.UPLOAD
                stub = self.stub_upstream(
                    *[httpx.ReadTimeout("slow") for _ in range(LIMIT + 1)],
                    *([httpx.Response(200, json=base.ME_UPSTREAM)] * proof),
                    httpx.Response(success, json=answer),
                )

                for _ in range(LIMIT + 1):
                    response = self.post(path, body, headers=headers)
                    self.assertEqual(
                        response.status_code, 503 if proof else 504
                    )
                response = self.post(path, body, headers=headers)

                self.assertEqual(response.status_code, success)
                self.assertEqual(len(stub.requests), LIMIT + 2 + proof)

    def test_docs_say_what_to_do_after_the_504(self):
        paths = self.client.get("/openapi.json").json()["paths"]
        for path, lookup in (
            ("/inv-mgr/v1/sds-requests", "`GET /sds-requests`"),
            ("/inv-mgr/v1/product-lists", "`GET /product-lists`"),
        ):
            with self.subTest(path=path):
                operation = paths[path]["post"]
                for text in (
                    operation["description"],
                    operation["responses"]["504"]["description"],
                ):
                    self.assertIn("UPSTREAM_TIMEOUT", text)
                    self.assertIn("may have been made", text)
                    self.assertIn(lookup, text)
                    self.assertIn("before sending it again", text)
        self.assertIn(
            "`updatedAfter`",
            paths["/inv-mgr/v1/sds-requests"]["post"]["description"],
        )
        for method, path, _ in REPEATABLE:
            public = "/inv-mgr/v1/" + path
            for literal, template in (
                ("12", "{id}"),
                ("5501", "{id}"),
                (str(requests.REQUEST_ID), "{id}"),
            ):
                public = public.replace(f"/{literal}", f"/{template}")
            with self.subTest(documented=public):
                responses = paths[public][method.lower()]["responses"]
                self.assertNotIn("504", responses)


def _hit(**product_and_list):
    hit = copy.deepcopy(audit.HIT_UPSTREAM)
    for name, value in product_and_list.items():
        part, field = name.split("__")
        hit[part][field] = value
    return hit


class HitSchemaTest(audit.ComplianceAuditTestCase):
    def hits(self, hit):
        self.stub_upstream(httpx.Response(200, json=_page(hit)))
        return self.get("restricted-list-hits")

    def test_bad_optional_values_are_null(self):
        for name, value, public_part, public_field in (
            ("product__sds_id", "jane.doe@example.com", "product", "sdsId"),
            ("product__sds_id", "9101", "product", "sdsId"),
            ("product__sds_id", 0, "product", "sdsId"),
            ("product__sds_id", True, "product", "sdsId"),
            ("product__name", 5, "product", "name"),
            ("product__location_id", "31", "product", "locationId"),
            ("product__location_id", True, "product", "locationId"),
            ("substance__cas_number", 67641, "substance", "casNumber"),
            ("list__id", True, "list", "id"),
            ("list__id", "7", "list", "id"),
            ("list__name", 5, "list", "name"),
            ("list__short_name", ["EL"], "list", "shortName"),
        ):
            with self.subTest(name=name, value=value):
                response = self.hits(_hit(**{name: value}))

                self.assertEqual(response.status_code, 200)
                item = response.json()["items"][0]
                self.assertIsNone(item[public_part][public_field])
                self.assertNotIn("jane.doe", response.text)

    def test_bad_text_on_the_hit_is_null(self):
        for field in ("concentration", "details"):
            with self.subTest(field=field):
                hit = copy.deepcopy(audit.HIT_UPSTREAM)
                hit[field] = 12

                response = self.hits(hit)

                self.assertEqual(response.status_code, 200)
                self.assertIsNone(response.json()["items"][0][field])

    def test_bad_required_values_are_unavailable(self):
        for name, value in (
            ("list__is_private", "yes"),
            ("list__is_private", 1),
            ("product__id", True),
            ("product__id", "812"),
        ):
            with self.subTest(name=name, value=value):
                response = self.hits(_hit(**{name: value}))

                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), UNAVAILABLE_ANSWER)

    def test_good_sds_id_is_still_a_token(self):
        response = self.hits(audit.HIT_UPSTREAM)

        self.assertEqual(response.status_code, 200)
        token = response.json()["items"][0]["product"]["sdsId"]
        self.assertIsInstance(token, str)
        self.assert_no_sds_integer(response)


class AuditEntrySchemaTest(audit.ComplianceAuditTestCase):
    def entries(self, entry):
        self.stub_upstream(httpx.Response(200, json=_page(entry)))
        return self.get("audit-logs")

    def test_bad_optional_values_are_null(self):
        for field, value, public in (
            ("occurred_at", 5, "occurredAt"),
            ("product_id", "812", "productId"),
            ("product_id", True, "productId"),
            ("location_id", "31", "locationId"),
            ("action", 5, "action"),
            ("api_key_id", True, "apiKeyId"),
            ("user", {"id": "44", "name": "Olga Owner"}, "user"),
            ("user", "Olga Owner", "user"),
        ):
            with self.subTest(field=field, value=value):
                response = self.entries(audit._entry(**{field: value}))

                self.assertEqual(response.status_code, 200)
                self.assertIsNone(response.json()["items"][0][public])

    def test_user_name_of_the_wrong_type_is_null(self):
        response = self.entries(audit._entry(user={"id": 44, "name": 5}))

        self.assertEqual(
            response.json()["items"][0]["user"], {"id": 44, "name": None}
        )

    def test_bad_required_values_are_unavailable(self):
        for field, value in (
            ("id", 90211),
            ("object_type", True),
            ("via", 5),
        ):
            with self.subTest(field=field, value=value):
                response = self.entries(audit._entry(**{field: value}))

                self.assertEqual(response.status_code, 503)


class SdsRequestSchemaTest(requests.SdsRequestWriteTestCase):
    def test_match_answer_is_not_coerced(self):
        for overrides, status_code, check in (
            ({"sds_request_id": "9101"}, 503, None),
            ({"sds_request_id": True}, 503, None),
            ({"sds_request_status": 5}, 200, "sdsRequestStatus"),
        ):
            with self.subTest(overrides=overrides):
                self.stub_upstream(
                    httpx.Response(
                        200, json={**requests.MATCH_UPSTREAM, **overrides}
                    )
                )

                response = self.post(requests.MATCH, requests.MATCH_BODY)

                self.assertEqual(response.status_code, status_code)
                if check:
                    self.assertIsNone(response.json()[check])

    def test_create_answer_is_not_coerced(self):
        for overrides, public in (
            ({"product_name": 5}, "productName"),
            ({"supplier": True}, "supplier"),
            ({"location_id": "12"}, "locationId"),
            ({"location_id": True}, "locationId"),
            ({"status": 5}, "status"),
            ({"created_at": 1}, "createdAt"),
            ({"created_by": {"id": True, "name": "x"}}, "createdBy"),
        ):
            with self.subTest(overrides=overrides):
                self.stub_upstream(
                    httpx.Response(
                        201, json={**requests.CREATED_UPSTREAM, **overrides}
                    )
                )

                response = self.post(requests.CREATE, requests.CREATE_BODY)

                self.assertEqual(response.status_code, 201)
                self.assertIsNone(response.json()[public])

    def test_create_answer_with_a_bad_id_is_unavailable(self):
        for value in ("9101", True):
            with self.subTest(value=value):
                self.stub_upstream(
                    httpx.Response(
                        201, json={**requests.CREATED_UPSTREAM, "id": value}
                    )
                )

                response = self.post(requests.CREATE, requests.CREATE_BODY)

                self.assertEqual(response.status_code, 503)


class HeavyLimitDocsTest(writes.WriteRouteTestCase):
    HEAVY = (
        ("/inv-mgr/v1/products/sds", "post"),
        ("/inv-mgr/v1/products/by-url", "post"),
        ("/inv-mgr/v1/products/by-pdf", "post"),
        ("/inv-mgr/v1/product-lists", "post"),
        ("/inv-mgr/v1/restricted-list-hits", "get"),
        ("/inv-mgr/v1/audit-logs", "get"),
    )

    def test_every_heavy_route_names_the_shared_limit(self):
        paths = self.client.get("/openapi.json").json()["paths"]
        for path, method in self.HEAVY:
            with self.subTest(path=path):
                description = paths[path][method]["description"]
                self.assertIn("All heavy routes share one limit", description)
                self.assertIn("By default", description)
                self.assertIn("can differ per company", description)
                for other, other_method in self.HEAVY:
                    route = f"`{other_method.upper()} {other[11:]}`"
                    self.assertIn(route, description)


class ErrorDetailsTest(base.InvMgrTestCase):
    def details(self, status_code, error_code, **extra):
        body = {"success": False, "error_code": error_code, **extra}
        return error_from_upstream(status_code, body, None).details

    def test_rate_limit_name_only_when_upstream_has_it(self):
        for name in (
            "global",
            "key_minute",
            "customer_minute",
            "customer_day",
            "heavy",
            "search_minute",
            "concurrent",
        ):
            with self.subTest(limit=name):
                self.assertEqual(
                    self.details(429, "INV_MGR_API_RATE_LIMITED", limit=name),
                    {"limit": name},
                )
        for value in ({"name": "heavy"}, ["heavy"], 10, True, "", "other"):
            with self.subTest(limit=value):
                self.assertEqual(
                    self.details(429, "INV_MGR_API_RATE_LIMITED", limit=value),
                    {},
                )

    def test_max_only_as_a_non_negative_integer(self):
        for value, expected in (
            (200, {"field": "rows", "max": 200}),
            (0, {"field": "rows", "max": 0}),
            (True, {"field": "rows"}),
            (-1, {"field": "rows"}),
            (2.5, {"field": "rows"}),
            ("200", {"field": "rows"}),
            ({"n": 1}, {"field": "rows"}),
        ):
            with self.subTest(max=value):
                self.assertEqual(
                    self.details(
                        400,
                        "INV_MGR_API_LIMIT_TOO_HIGH",
                        field="rows",
                        max=value,
                    ),
                    expected,
                )

    def test_required_scope_only_as_text(self):
        self.assertEqual(
            self.details(
                403, "INV_MGR_API_SCOPE_REQUIRED", required_scope="sds:read"
            ),
            {"requiredScope": "sds:read"},
        )
        for value in ({"scope": "sds:read"}, ["sds:read"], True, 1, ""):
            with self.subTest(required_scope=value):
                self.assertEqual(
                    self.details(
                        403, "INV_MGR_API_SCOPE_REQUIRED", required_scope=value
                    ),
                    {},
                )

    def test_ids_keep_integers_and_text_only(self):
        for ids, expected in (
            ([12, 13], {"ids": [12, 13]}),
            (["c2b7a3e0-0000-4000-8000-000000000001"], None),
            ([True, 12, {"id": 1}, None, 1.5, "", [3]], {"ids": [12]}),
            ([True, {"id": 1}], {}),
            ({"id": 12}, {}),
        ):
            with self.subTest(ids=ids):
                self.assertEqual(
                    self.details(404, "INV_MGR_API_NOT_FOUND", ids=ids),
                    expected if expected is not None else {"ids": ids},
                )

    def test_rate_limit_route_answer_drops_an_object(self):
        self.stub_upstream(
            httpx.Response(
                429,
                json=_envelope(
                    "INV_MGR_API_RATE_LIMITED", limit={"bucket": "heavy"}
                ),
                headers={"Retry-After": "7"},
            )
        )

        response = self.get_me(base.KEY_HEADER)

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.json(), {"message": "RATE_LIMITED", "details": {}}
        )
        self.assertEqual(response.headers["Retry-After"], "7")
