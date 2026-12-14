"""Contract tests of the INV MGR API restricted-list hits and audit log
(DIMA-11408, slice 4c): GET /restricted-list-hits and GET /audit-logs.

The upstream fixtures follow the plan section "sdsadmin responses (slice
4c)" and sdsadmin's inv_mgr_api/restricted_hits.py and audit_log.py.
sdsadmin is an httpx MockTransport, as in test_inv_mgr_routes.
"""

import copy

# isort: off
# First: it sets the test environment before app settings load.
from tests import test_inv_mgr_routes as base
from tests import test_inv_mgr_library_routes as library
from tests import test_inv_mgr_list_routes as lists

import httpx  # noqa: E402

from app.core.config import settings  # noqa: E402

# isort: on

LEAK = base.LEAK
_envelope = base._envelope
_page = lists._page
_public_page = lists._public_page
_sds_id = library._sds_id

# SDS integers of the fixtures: none may appear in a public body.
HIT_SDS = 285382
OLD_SDS = 391204
NEW_SDS = 418877
SDS_INTEGERS = (HIT_SDS, OLD_SDS, NEW_SDS)

HIT_UPSTREAM = {
    "product": {
        "id": 812,
        "name": "Acetone",
        "location_id": 31,
        "sds_id": HIT_SDS,
    },
    "substance": {
        "name": "Acetone",
        "cas_number": "67-64-1",
        "ec_number": "200-662-2",
    },
    "list": {
        "id": 7,
        "name": "Example list",
        "short_name": "EL",
        "is_private": False,
    },
    "concentration": "10% - 20%",
    "details": "Restricted above 1%",
}
# Without the SDS id, a token checked separately.
HIT_PUBLIC = {
    "product": {"id": 812, "name": "Acetone", "locationId": 31},
    "substance": {
        "name": "Acetone",
        "casNumber": "67-64-1",
        "ecNumber": "200-662-2",
    },
    "list": {
        "id": 7,
        "name": "Example list",
        "shortName": "EL",
        "isPrivate": False,
    },
    "concentration": "10% - 20%",
    "details": "Restricted above 1%",
}
PRIVATE_HIT_UPSTREAM = {
    "product": {"id": 813, "name": None, "location_id": 31, "sds_id": None},
    "substance": {"name": None, "cas_number": None, "ec_number": None},
    "list": {
        "id": 3,
        "name": "Own list",
        "short_name": None,
        "is_private": True,
    },
    "concentration": None,
    "details": None,
}
PRIVATE_HIT_PUBLIC = {
    "product": {"id": 813, "name": None, "locationId": 31, "sdsId": None},
    "substance": {"name": None, "casNumber": None, "ecNumber": None},
    "list": {
        "id": 3,
        "name": "Own list",
        "shortName": None,
        "isPrivate": True,
    },
    "concentration": None,
    "details": None,
}

USER = {"id": 44, "name": "Olga Owner"}


def _entry(**overrides):
    entry = {
        "id": "product-90211",
        "occurred_at": "2026-03-01T12:01:00Z",
        "user": USER,
        "object_type": "product",
        "product_id": 812,
        "location_id": 31,
        "action": "edit",
        "changes": [{"field": "sku", "old": "SKU-1", "new": "SKU-2"}],
        "via": "inv_mgr_api",
        "api_key_id": 17,
    }
    entry.update(overrides)
    return entry


def _public_entry(**overrides):
    entry = {
        "id": "product-90211",
        "occurredAt": "2026-03-01T12:01:00Z",
        "user": USER,
        "objectType": "product",
        "productId": 812,
        "locationId": 31,
        "action": "edit",
        "changes": [{"field": "sku", "old": "SKU-1", "new": "SKU-2"}],
        "via": "inv_mgr_api",
        "apiKeyId": 17,
    }
    entry.update(overrides)
    return entry


LOCATION_ENTRY_UPSTREAM = _entry(
    id="location-55",
    user=None,
    object_type="location",
    product_id=None,
    location_id=31,
    action="edit",
    changes=[
        {"field": "name", "old": "Room", "new": "Room 1"},
        {
            "field": "parent",
            "old": None,
            "new": {"id": 7, "name": "Building"},
        },
    ],
    via="system",
    api_key_id=None,
)
LOCATION_ENTRY_PUBLIC = _public_entry(
    id="location-55",
    user=None,
    objectType="location",
    productId=None,
    locationId=31,
    action="edit",
    changes=[
        {"field": "name", "old": "Room", "new": "Room 1"},
        {
            "field": "parent",
            "old": None,
            "new": {"id": 7, "name": "Building"},
        },
    ],
    via="system",
    apiKeyId=None,
)

# Every product field sdsadmin's allow-list sends: upstream change ->
# public change. The `sds` change is checked separately (tokens).
PRODUCT_CHANGES = [
    (
        {"field": "product_name", "old": "Acetone", "new": "Acetone 99%"},
        {"field": "productName", "old": "Acetone", "new": "Acetone 99%"},
    ),
    (
        {"field": "supplier", "old": "Acme", "new": "Acme AS"},
        {"field": "supplier", "old": "Acme", "new": "Acme AS"},
    ),
    (
        {"field": "product_code", "old": None, "new": "A-1"},
        {"field": "productCode", "old": None, "new": "A-1"},
    ),
    (
        {"field": "sku", "old": "S-1", "new": "S-2"},
        {"field": "sku", "old": "S-1", "new": "S-2"},
    ),
    (
        {"field": "ean", "old": "", "new": "7340165034308"},
        {"field": "ean", "old": "", "new": "7340165034308"},
    ),
    (
        # A number stored by an old code path is shown as text.
        {"field": "upc", "old": None, "new": 12345},
        {"field": "upc", "old": None, "new": "12345"},
    ),
    (
        {"field": "external_system_id", "old": "E-1", "new": "E-2"},
        {"field": "externalSystemId", "old": "E-1", "new": "E-2"},
    ),
    (
        {
            "field": "external_system_url",
            "old": None,
            "new": "https://erp.example.test/9",
        },
        {
            "field": "externalSystemUrl",
            "old": None,
            "new": "https://erp.example.test/9",
        },
    ),
    (
        {"field": "chemical_name_synonyms", "old": "", "new": "Propanone"},
        {"field": "chemicalNameSynonyms", "old": "", "new": "Propanone"},
    ),
    (
        {"field": "sds_request_status", "old": "new", "new": "completed"},
        {"field": "sdsRequestStatus", "old": "new", "new": "completed"},
    ),
    (
        {"field": "is_archived", "old": False, "new": True},
        {"field": "isArchived", "old": False, "new": True},
    ),
    (
        {
            "field": "location",
            "old": {"id": 7, "name": "Building"},
            "new": {"id": 31, "name": "Room 1"},
        },
        {
            "field": "location",
            "old": {"id": 7, "name": "Building"},
            "new": {"id": 31, "name": "Room 1"},
        },
    ),
    (
        {"field": "copied_from_product_id", "old": None, "new": 700},
        {"field": "copiedFromProductId", "old": None, "new": 700},
    ),
    (
        {"field": "replaced_by_product_id", "old": None, "new": 900},
        {"field": "replacedByProductId", "old": None, "new": 900},
    ),
    (
        {"field": "replacing_product_id", "old": 650, "new": None},
        {"field": "replacingProductId", "old": 650, "new": None},
    ),
]
LOCATION_CHANGES = [
    (
        {"field": "name", "old": "A", "new": "B"},
        {"field": "name", "old": "A", "new": "B"},
    ),
    (
        {"field": "description", "old": "", "new": "Second floor"},
        {"field": "description", "old": "", "new": "Second floor"},
    ),
    (
        {"field": "is_archived", "old": True, "new": False},
        {"field": "isArchived", "old": True, "new": False},
    ),
    (
        {"field": "parent", "old": {"id": 3, "name": "Site"}, "new": None},
        {"field": "parent", "old": {"id": 3, "name": "Site"}, "new": None},
    ),
]
SDS_CHANGE_UPSTREAM = {
    "field": "sds",
    "old": {"sds_id": OLD_SDS, "product_name": "Acetone", "supplier": "Acme"},
    "new": {
        "sds_id": NEW_SDS,
        "product_name": "Acetone 2",
        "supplier": "Acme AS",
    },
}

ROUTES = {
    "restricted-list-hits": (
        "restricted-list-hits/",
        {
            "locationId": "location_id",
            "listId": "list_id",
            "privateListId": "private_list_id",
            "cursor": "cursor",
            "limit": "limit",
        },
    ),
    "audit-logs": (
        "audit-logs/",
        {
            "locationId": "location_id",
            "productId": "product_id",
            "fromDate": "from_date",
            "toDate": "to_date",
            "cursor": "cursor",
            "limit": "limit",
        },
    ),
}
PARAM_VALUES = {
    "locationId": "31",
    "listId": "7",
    "privateListId": "3",
    "productId": "812",
    "fromDate": "2026-01-01",
    "toDate": "2026-03-31T23:00:00Z",
    "cursor": "eyJhIjpbODEyLDBdfQ:1tX:Ab",
    "limit": "50",
}


class ComplianceAuditTestCase(lists.ListRouteTestCase):
    def assert_no_sds_integer(self, response):
        for number in SDS_INTEGERS:
            self.assertNotIn(str(number), response.text)


class ForwardingTest(ComplianceAuditTestCase):
    def test_every_parameter_is_renamed(self):
        for path, (upstream_path, names) in ROUTES.items():
            with self.subTest(path=path):
                stub = self.stub_upstream(httpx.Response(200, json=_page()))
                sent = {public: PARAM_VALUES[public] for public in names}

                with self.with_secret():
                    response = self.get(path, sent)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(stub.requests), 1)
                self.assert_upstream(
                    stub.requests[0],
                    "GET",
                    upstream_path,
                    {names[public]: value for public, value in sent.items()},
                )

    def test_no_parameter_forwards_none(self):
        for path, (upstream_path, _) in ROUTES.items():
            with self.subTest(path=path):
                stub = self.stub_upstream(httpx.Response(200, json=_page()))

                with self.with_secret():
                    self.get(path)

                self.assert_upstream(stub.requests[0], "GET", upstream_path)

    def test_values_are_forwarded_as_sent_and_upstream_judges_them(self):
        # As on GET /products and the slice 4a lists: sdsadmin checks the
        # value and its `field` comes back camelCased.
        for path, public, value, upstream_name in (
            ("restricted-list-hits", "locationId", "abc", "location_id"),
            ("restricted-list-hits", "listId", "1.5", "list_id"),
            ("restricted-list-hits", "privateListId", "-1", "private_list_id"),
            ("restricted-list-hits", "limit", "0", "limit"),
            ("audit-logs", "productId", "x", "product_id"),
            ("audit-logs", "fromDate", "01/31/2026", "from_date"),
            ("audit-logs", "toDate", "yesterday", "to_date"),
            ("audit-logs", "cursor", "forged", "cursor"),
        ):
            with self.subTest(path=path, public=public):
                stub = self.stub_upstream(
                    httpx.Response(
                        400,
                        json=_envelope(
                            "INV_MGR_API_INVALID_REQUEST", field=upstream_name
                        ),
                    )
                )

                response = self.get(path, {public: value})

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
                self.assertNotIn(LEAK, response.text)

    def test_from_date_after_to_date_is_400_on_to_date(self):
        stub = self.stub_upstream(
            httpx.Response(
                400,
                json=_envelope("INV_MGR_API_INVALID_REQUEST", field="to_date"),
            )
        )

        response = self.get(
            "audit-logs", {"fromDate": "2026-03-01", "toDate": "2026-01-01"}
        )

        self.assertEqual(
            dict(stub.requests[0].url.params),
            {"from_date": "2026-03-01", "to_date": "2026-01-01"},
        )
        self.assertEqual(
            response.json(),
            {"message": "INVALID_REQUEST", "details": {"field": "toDate"}},
        )

    def test_unknown_and_snake_case_parameters_are_400_without_call(self):
        for path, name in (
            ("restricted-list-hits", "location_id"),
            ("restricted-list-hits", "list_id"),
            ("restricted-list-hits", "private_list_id"),
            ("restricted-list-hits", "productId"),
            ("restricted-list-hits", "page"),
            ("audit-logs", "product_id"),
            ("audit-logs", "from_date"),
            ("audit-logs", "to_date"),
            ("audit-logs", "listId"),
            ("audit-logs", "user"),
        ):
            with self.subTest(path=path, name=name):
                stub = self.stub_upstream()

                response = self.get(path, {name: "1"})

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {"message": "INVALID_REQUEST", "details": {"field": name}},
                )
                self.assertEqual(stub.requests, [])

    def test_repeated_parameter_is_400_without_call(self):
        for path, (_, names) in ROUTES.items():
            for name in names:
                with self.subTest(path=path, name=name):
                    stub = self.stub_upstream()

                    response = self.get(
                        path,
                        [
                            (name, PARAM_VALUES[name]),
                            (name, PARAM_VALUES[name]),
                        ],
                    )

                    self.assertEqual(
                        response.json(),
                        {
                            "message": "INVALID_REQUEST",
                            "details": {"field": name},
                        },
                    )
                    self.assertEqual(stub.requests, [])

    def test_trailing_slash_is_served_not_redirected(self):
        for path in ROUTES:
            with self.subTest(path=path):
                stub = self.stub_upstream(httpx.Response(200, json=_page()))

                response = self.get(path + "/")

                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(stub.requests), 1)


class HitsResponseTest(ComplianceAuditTestCase):
    def test_exact_public_body_with_opaque_sds_id(self):
        self.stub_upstream(
            httpx.Response(200, json=_page(HIT_UPSTREAM, PRIVATE_HIT_UPSTREAM))
        )

        response = self.get("restricted-list-hits")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        token = body["items"][0]["product"].pop("sdsId")
        self.assertEqual(_sds_id(token), HIT_SDS)
        self.assertEqual(
            body, _public_page(HIT_PUBLIC, PRIVATE_HIT_PUBLIC, total=2)
        )
        self.assert_no_sds_integer(response)

    def test_paging_fields_pass(self):
        self.stub_upstream(
            httpx.Response(
                200,
                json=_page(
                    HIT_UPSTREAM,
                    total=9,
                    has_more=True,
                    next_cursor="eyJhIjpbODEyLDBdfQ:1tX:Ab",
                ),
            )
        )

        body = self.get("restricted-list-hits", {"limit": "1"}).json()

        self.assertEqual(body["totalCount"], 9)
        self.assertTrue(body["hasMore"])
        self.assertEqual(body["nextCursor"], "eyJhIjpbODEyLDBdfQ:1tX:Ab")

    def test_fields_not_in_the_schema_are_dropped(self):
        extra = copy.deepcopy(HIT_UPSTREAM)
        extra["linked_sds_pdf_id"] = HIT_SDS
        extra["user_email"] = "olga@example.test"
        extra["product"]["sds_pdf_id"] = HIT_SDS
        extra["product"]["download_link"] = "files/tok/"
        extra["list"]["created_by"] = "olga@example.test"
        self.stub_upstream(httpx.Response(200, json=_page(extra)))

        response = self.get("restricted-list-hits")

        body = response.json()
        body["items"][0]["product"].pop("sdsId")
        self.assertEqual(body, _public_page(HIT_PUBLIC))
        for text in ("@", "files/", str(HIT_SDS)):
            self.assertNotIn(text, response.text)

    def test_a_broken_upstream_body_is_503_without_text(self):
        self.stub_upstream(httpx.Response(200, json=_page({"product": LEAK})))

        response = self.get("restricted-list-hits")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(), {"message": "UNAVAILABLE", "details": {}}
        )


class AuditResponseTest(ComplianceAuditTestCase):
    def audit(self, *entries, **page):
        self.stub_upstream(httpx.Response(200, json=_page(*entries, **page)))
        response = self.get("audit-logs")
        self.assertEqual(response.status_code, 200)
        self.assert_no_sds_integer(response)
        return response

    def test_exact_public_body(self):
        response = self.audit(_entry(), LOCATION_ENTRY_UPSTREAM)

        self.assertEqual(
            response.json(),
            _public_page(_public_entry(), LOCATION_ENTRY_PUBLIC),
        )

    def test_paging_fields_pass(self):
        response = self.audit(
            _entry(), total=40, has_more=True, next_cursor="c-next"
        )

        body = response.json()
        self.assertEqual(body["totalCount"], 40)
        self.assertTrue(body["hasMore"])
        self.assertEqual(body["nextCursor"], "c-next")

    def test_every_product_field_is_renamed_and_typed(self):
        upstream = [change for change, _ in PRODUCT_CHANGES]
        public = [change for _, change in PRODUCT_CHANGES]

        response = self.audit(_entry(changes=upstream))

        self.assertEqual(response.json()["items"][0]["changes"], public)

    def test_every_location_field_is_renamed_and_typed(self):
        upstream = [change for change, _ in LOCATION_CHANGES]
        public = [change for _, change in LOCATION_CHANGES]

        response = self.audit({**LOCATION_ENTRY_UPSTREAM, "changes": upstream})

        self.assertEqual(response.json()["items"][0]["changes"], public)

    def test_sds_change_carries_opaque_ids_only(self):
        response = self.audit(
            _entry(action="change_sds", changes=[SDS_CHANGE_UPSTREAM])
        )

        change = response.json()["items"][0]["changes"][0]
        self.assertEqual(change["field"], "sds")
        self.assertEqual(
            set(change["old"]), {"sdsId", "productName", "supplier"}
        )
        self.assertEqual(_sds_id(change["old"]["sdsId"]), OLD_SDS)
        self.assertEqual(_sds_id(change["new"]["sdsId"]), NEW_SDS)
        self.assertEqual(change["old"]["productName"], "Acetone")
        self.assertEqual(change["new"]["supplier"], "Acme AS")

    def test_matched_sds_has_null_old_value(self):
        response = self.audit(
            _entry(
                action="match",
                changes=[{**SDS_CHANGE_UPSTREAM, "old": None}],
            )
        )

        change = response.json()["items"][0]["changes"][0]
        self.assertIsNone(change["old"])
        self.assertEqual(_sds_id(change["new"]["sdsId"]), NEW_SDS)

    def test_no_sds_integer_anywhere_for_every_field_type(self):
        # Every change kind in one page, plus the SDS integers where a
        # value of another type is expected: none reaches the client.
        changes = [change for change, _ in PRODUCT_CHANGES] + [
            SDS_CHANGE_UPSTREAM,
            {"field": "sds", "old": OLD_SDS, "new": str(NEW_SDS)},
            {"field": "product_name", "old": {"sds_id": OLD_SDS}, "new": []},
            {
                "field": "location",
                "old": {"id": 7, "name": "B", "sds_id": OLD_SDS},
                "new": {"sds_id": NEW_SDS},
            },
            {"field": "linked_sds_pdf", "old": OLD_SDS, "new": NEW_SDS},
            {"field": "sds_id", "old": OLD_SDS, "new": NEW_SDS},
        ]
        entry = _entry(changes=changes, linked_sds_pdf_id=NEW_SDS)

        response = self.audit(entry, LOCATION_ENTRY_UPSTREAM)

        tokens = [
            value["sdsId"]
            for change in response.json()["items"][0]["changes"]
            for value in (change["old"], change["new"])
            if isinstance(value, dict) and "sdsId" in value
        ]
        self.assertEqual([_sds_id(t) for t in tokens], [OLD_SDS, NEW_SDS])

    def test_fields_not_in_the_mapping_are_dropped(self):
        changes = [
            {"field": "sku", "old": "S-1", "new": "S-2"},
            # Invented, and fields sdsadmin's allow-list drops today.
            {"field": "brand_new_field", "old": "x", "new": "y"},
            {
                "field": "responsible_person",
                "old": None,
                "new": "olga@example.test",
            },
            {"field": "assigned_user", "old": 1, "new": "olga@example.test"},
            {"field": "comment", "old": "", "new": "call olga@example.test"},
            # sdsadmin's stored key names are not public field names.
            {"field": "department", "old": None, "new": {"id": 1}},
            {"field": "product_name ", "old": "a", "new": "b"},
            {"field": "productName", "old": "a", "new": "b"},
            # A location field on a product entry.
            {"field": "parent", "old": None, "new": {"id": 3, "name": "S"}},
        ]

        response = self.audit(_entry(changes=changes))

        self.assertEqual(
            response.json()["items"][0]["changes"],
            [{"field": "sku", "old": "S-1", "new": "S-2"}],
        )
        self.assertNotIn("@", response.text)

    def test_unknown_keys_inside_values_are_dropped(self):
        changes = [
            {
                "field": "location",
                "old": {"id": 7, "name": "B", "email": "olga@example.test"},
                "new": {"id": 31, "name": "R", "path": "/media/x"},
            },
            {
                "field": "sds",
                "old": None,
                "new": {
                    **SDS_CHANGE_UPSTREAM["new"],
                    "download_link": "files/tok/",
                    "producer_email": "sds@example.test",
                },
            },
        ]

        response = self.audit(_entry(changes=changes))

        location, sds = response.json()["items"][0]["changes"]
        self.assertEqual(location["old"], {"id": 7, "name": "B"})
        self.assertEqual(location["new"], {"id": 31, "name": "R"})
        self.assertEqual(set(sds["new"]), {"sdsId", "productName", "supplier"})
        for text in ("@", "/media/", "files/"):
            self.assertNotIn(text, response.text)

    def test_values_of_an_unexpected_type_are_null(self):
        changes = [
            {"field": "sku", "old": {"a": 1}, "new": ["S-2"]},
            {"field": "ean", "old": True, "new": None},
            {"field": "is_archived", "old": "false", "new": 1},
            {"field": "location", "old": "Room 1", "new": {"id": "31"}},
            {"field": "location", "old": 31, "new": {"name": "R"}},
            {"field": "sds", "old": {"sds_id": "5"}, "new": {"sds_id": True}},
            {"field": "sds", "old": {"sds_id": 0}, "new": [NEW_SDS]},
            {"field": "copied_from_product_id", "old": "700", "new": True},
            {"field": "replaced_by_product_id", "old": 1.5, "new": {}},
            {"field": "upc"},
        ]

        response = self.audit(_entry(changes=changes))

        public = response.json()["items"][0]["changes"]
        self.assertEqual(len(public), len(changes))
        for change in public:
            with self.subTest(field=change["field"]):
                self.assertIsNone(change["old"])
                self.assertIsNone(change["new"])

    def test_location_without_a_name_keeps_its_id(self):
        response = self.audit(
            _entry(
                action="move",
                changes=[
                    {
                        "field": "location",
                        "old": {"id": 7, "name": None},
                        "new": {"id": 31, "name": 12},
                    }
                ],
            )
        )

        change = response.json()["items"][0]["changes"][0]
        self.assertEqual(change["old"], {"id": 7, "name": None})
        self.assertEqual(change["new"], {"id": 31, "name": "12"})

    def test_malformed_changes_are_an_empty_list(self):
        for changes in (None, "sku", {"field": "sku"}, [None, "x", 3, []]):
            with self.subTest(changes=changes):
                response = self.audit(_entry(changes=changes))

                self.assertEqual(response.json()["items"][0]["changes"], [])

    def test_missing_changes_is_an_empty_list(self):
        entry = _entry()
        del entry["changes"]

        response = self.audit(entry)

        self.assertEqual(response.json()["items"][0]["changes"], [])

    def test_unknown_object_type_shows_no_change(self):
        response = self.audit(
            _entry(object_type="customer", changes=PRODUCT_CHANGES[0][:1])
        )

        item = response.json()["items"][0]
        self.assertEqual(item["objectType"], "customer")
        self.assertEqual(item["changes"], [])

    def test_create_entry_has_no_changes(self):
        response = self.audit(_entry(action="create", changes=[]))

        self.assertEqual(response.json()["items"][0]["changes"], [])

    def test_via_values_and_unknown_values_pass(self):
        for via, key_id, user in (
            ("app", None, USER),
            ("inv_mgr_api", 17, USER),
            ("system", None, None),
            ("sds_manager", None, None),
            ("something_new", None, None),
        ):
            with self.subTest(via=via):
                response = self.audit(
                    _entry(via=via, api_key_id=key_id, user=user)
                )

                item = response.json()["items"][0]
                self.assertEqual(item["via"], via)
                self.assertEqual(item["apiKeyId"], key_id)
                self.assertEqual(item["user"], user)

    def test_user_is_id_and_name_only(self):
        response = self.audit(
            _entry(user={**USER, "email": "olga@example.test", "phone": "1"})
        )

        self.assertEqual(response.json()["items"][0]["user"], USER)
        self.assertNotIn("@", response.text)

    def test_entry_fields_not_in_the_schema_are_dropped(self):
        response = self.audit(
            _entry(
                log={"comment": "olga@example.test"},
                updated_by_email="olga@example.test",
                sds_id=NEW_SDS,
            )
        )

        self.assertEqual(response.json(), _public_page(_public_entry()))
        self.assertNotIn("@", response.text)

    def test_a_broken_upstream_body_is_503_without_text(self):
        for body in (
            _page({"id": None, "changes": [], "via": LEAK}),
            {"items": "x"},
            [LEAK],
        ):
            with self.subTest(body=str(body)[:30]):
                self.stub_upstream(httpx.Response(200, json=body))

                response = self.get("audit-logs")

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json(), {"message": "UNAVAILABLE", "details": {}}
                )
                self.assertNotIn(LEAK, response.text)


class ErrorTest(ComplianceAuditTestCase):
    def error(self, path, status_code, body, params=None, headers=None):
        self.stub_upstream(
            httpx.Response(status_code, json=body, headers=headers)
        )
        response = self.get(path, params)
        self.assertNotIn(LEAK, response.text)
        return response

    def each_route(self, status_code, body, headers=None):
        for path in ROUTES:
            with self.subTest(path=path):
                yield self.error(path, status_code, body, headers=headers)

    def test_not_found_names_only_the_ids_sent(self):
        for path, params, upstream_ids, public in (
            ("restricted-list-hits", {"locationId": "31"}, [31], [31]),
            ("restricted-list-hits", {"listId": "7"}, [7], [7]),
            ("restricted-list-hits", {"privateListId": "3"}, [3], [3]),
            ("audit-logs", {"productId": "812"}, [812], [812]),
            ("audit-logs", {"locationId": "0031"}, [31], [31]),
            # An id the client did not send is never named.
            ("audit-logs", {"productId": "812"}, [812, HIT_SDS], [812]),
            ("restricted-list-hits", {"listId": "7"}, [HIT_SDS], None),
            ("audit-logs", {}, [HIT_SDS], None),
            ("audit-logs", {"productId": "812"}, ["812"], None),
        ):
            with self.subTest(path=path, params=params, ids=upstream_ids):
                response = self.error(
                    path,
                    404,
                    _envelope("INV_MGR_API_NOT_FOUND", ids=upstream_ids),
                    params,
                )

                self.assertEqual(response.status_code, 404)
                details = {"ids": public} if public else {}
                self.assertEqual(
                    response.json(),
                    {"message": "ID_NOT_FOUND", "details": details},
                )
                self.assertNotIn(str(HIT_SDS), response.text)

    def test_invalid_request_field_is_camel_case(self):
        for path, field, public in (
            ("restricted-list-hits", "location_id", "locationId"),
            ("restricted-list-hits", "list_id", "listId"),
            ("restricted-list-hits", "private_list_id", "privateListId"),
            ("restricted-list-hits", "cursor", "cursor"),
            ("audit-logs", "product_id", "productId"),
            ("audit-logs", "from_date", "fromDate"),
            ("audit-logs", "to_date", "toDate"),
            ("audit-logs", "limit", "limit"),
        ):
            with self.subTest(path=path, field=field):
                response = self.error(
                    path,
                    400,
                    _envelope("INV_MGR_API_INVALID_REQUEST", field=field),
                )

                self.assertEqual(
                    response.json(),
                    {
                        "message": "INVALID_REQUEST",
                        "details": {"field": public},
                    },
                )

    def test_limit_too_high(self):
        for response in self.each_route(
            400,
            _envelope("INV_MGR_API_LIMIT_TOO_HIGH", field="limit", max=200),
        ):
            self.assertEqual(response.status_code, 400)
            self.assertEqual(
                response.json(),
                {
                    "message": "LIMIT_TOO_HIGH",
                    "details": {"field": "limit", "max": 200},
                },
            )

    def test_scope_required(self):
        for path, scope in (
            ("restricted-list-hits", "compliance:read"),
            ("audit-logs", "audit:read"),
        ):
            with self.subTest(path=path):
                response = self.error(
                    path,
                    403,
                    _envelope(
                        "INV_MGR_API_SCOPE_REQUIRED", required_scope=scope
                    ),
                )

                self.assertEqual(response.status_code, 403)
                self.assertEqual(
                    response.json(),
                    {
                        "message": "SCOPE_REQUIRED",
                        "details": {"requiredScope": scope},
                    },
                )

    def test_forbidden(self):
        for response in self.each_route(
            403, _envelope("DEFAULT_NOT_PERMISSION")
        ):
            self.assertEqual(
                response.json(), {"message": "FORBIDDEN", "details": {}}
            )

    def test_trial_without_the_api_is_plan_required(self):
        self.ip = "198.51.100.141"
        for response in self.each_route(
            403, _envelope("MCP_TRIAL_NOT_INCLUDED")
        ):
            self.assertEqual(
                response.json(), {"message": "PLAN_REQUIRED", "details": {}}
            )

    def test_heavy_bucket_429_passes_retry_after(self):
        for response in self.each_route(
            429,
            _envelope("INV_MGR_API_RATE_LIMITED", limit="heavy"),
            headers={"Retry-After": "120"},
        ):
            self.assertEqual(response.status_code, 429)
            self.assertEqual(
                response.json(),
                {"message": "RATE_LIMITED", "details": {"limit": "heavy"}},
            )
            self.assertEqual(response.headers.get("Retry-After"), "120")

    def test_database_budget_504_is_503_unavailable(self):
        for response in self.each_route(
            504,
            _envelope("DATABASE_UNAVAILABLE"),
            headers={"Retry-After": "3"},
        ):
            self.assertEqual(response.status_code, 503)
            self.assertEqual(
                response.json(), {"message": "UNAVAILABLE", "details": {}}
            )
            self.assertEqual(response.headers.get("Retry-After"), "3")

    def test_upstream_down_is_503(self):
        for path in ROUTES:
            with self.subTest(path=path):
                self.stub_upstream(httpx.ConnectError("down"))

                response = self.get(path)

                self.assertEqual(response.status_code, 503)

    def test_upstream_405_never_leaks(self):
        for response in self.each_route(405, {"detail": LEAK}):
            self.assertEqual(
                response.json(), {"message": "INVALID_REQUEST", "details": {}}
            )

    def test_other_method_at_the_gateway_is_405_in_the_envelope(self):
        for path in ROUTES:
            for method in ("POST", "PATCH", "DELETE"):
                with self.subTest(path=path, method=method):
                    stub = self.stub_upstream()

                    response = self.call(method, path)

                    self.assertEqual(response.status_code, 405)
                    self.assertEqual(
                        set(response.json()), {"message", "details"}
                    )
                    self.assertEqual(stub.requests, [])


class KeyGuardTest(ComplianceAuditTestCase):
    ip = "203.0.113.47"

    def limit(self):
        return int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])

    def test_key_is_checked_before_the_parameters(self):
        for number, path in enumerate(ROUTES):
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.client.get(
                    f"/inv-mgr/v1/{path}",
                    params={"typo": "1"},
                    headers={"X-Real-IP": f"192.0.2.{60 + number}"},
                )

                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["message"], "KEY_MISSING")
                self.assertEqual(stub.requests, [])

    def test_failed_keys_count_on_these_routes(self):
        for number, path in enumerate(ROUTES):
            with self.subTest(path=path):
                self.ip = f"203.0.113.{50 + number}"
                allowed = self.limit()
                stub = self.stub_upstream(
                    *[
                        httpx.Response(
                            401, json=_envelope("INV_MGR_API_KEY_INVALID")
                        )
                        for _ in range(allowed)
                    ]
                )
                bad = {"X-INV-MGR-API-KEY": "guess"}

                answers = [self.get(path, headers=bad) for _ in range(allowed)]
                refused = self.get(path, headers=bad)

                self.assertEqual(
                    {answer.status_code for answer in answers}, {401}
                )
                self.assertEqual(refused.status_code, 429)
                self.assertEqual(
                    refused.json()["details"], {"limit": "failed_key_ip"}
                )
                self.assertEqual(len(stub.requests), allowed)

    def test_heavy_limit_and_business_errors_do_not_count(self):
        calls = self.limit() + 1
        for number, (path, answer) in enumerate(
            (
                (
                    "restricted-list-hits",
                    _envelope("INV_MGR_API_RATE_LIMITED", limit="heavy"),
                ),
                ("audit-logs", _envelope("INV_MGR_API_NOT_FOUND", ids=[1])),
                ("audit-logs", _envelope("INV_MGR_API_SCOPE_REQUIRED")),
                ("restricted-list-hits", _envelope("DATABASE_UNAVAILABLE")),
            )
        ):
            with self.subTest(path=path, code=answer["error_code"]):
                self.ip = f"203.0.113.{60 + number}"
                status_code = {
                    "INV_MGR_API_RATE_LIMITED": 429,
                    "INV_MGR_API_NOT_FOUND": 404,
                    "INV_MGR_API_SCOPE_REQUIRED": 403,
                    "DATABASE_UNAVAILABLE": 504,
                }[answer["error_code"]]
                stub = self.stub_upstream(
                    *[
                        httpx.Response(status_code, json=answer)
                        for _ in range(calls)
                    ],
                    httpx.Response(200, json=_page()),
                )

                for _ in range(calls):
                    self.get(path)
                last = self.get(path)

                self.assertEqual(last.status_code, 200)
                self.assertEqual(len(stub.requests), calls + 1)


class ComplianceAuditOpenAPITest(ComplianceAuditTestCase):
    def schema(self):
        return self.client.get("/openapi.json").json()

    def test_operations_codes_and_descriptions(self):
        paths = self.schema()["paths"]

        for path, scope, texts in (
            (
                "/inv-mgr/v1/restricted-list-hits",
                "compliance:read",
                (
                    "two users of one company can see different hits",
                    "includeArchived=true",
                    "no separate numeric limit",
                    "region or country",
                    "first page",
                ),
            ),
            (
                "/inv-mgr/v1/audit-logs",
                "audit:read",
                (
                    "newest first",
                    "`inv_mgr_api`",
                    "`sds_manager`",
                    "`system`",
                    "MCP API also show as `app`",
                    "deleted products",
                    "archived or deleted locations",
                    "id and name only",
                    "`externalSystemUrl`",
                    "`copiedFromProductId`",
                    "`change_sds`",
                ),
            ),
        ):
            with self.subTest(path=path):
                self.assertEqual(set(paths[path]), {"get"})
                operation = paths[path]["get"]
                self.assertEqual(
                    set(operation["responses"]),
                    {"200", "400", "401", "403", "404", "429", "503"},
                )
                self.assertEqual(operation["tags"], ["INV MGR API"])
                self.assertEqual(operation["security"], [{"InvMgrApiKey": []}])
                description = operation["description"]
                for text in (scope, "10 calls per 3 minutes per company"):
                    self.assertIn(text, description)
                for text in texts:
                    self.assertIn(text, description)
                self.assertIn(
                    "heavy", operation["responses"]["429"]["description"]
                )

    def test_parameters(self):
        paths = self.schema()["paths"]

        def params(path):
            return {
                param["name"]: (param["in"], param["schema"]["type"])
                for param in paths[path]["get"].get("parameters", [])
            }

        self.assertEqual(
            params("/inv-mgr/v1/restricted-list-hits"),
            {
                "locationId": ("query", "integer"),
                "listId": ("query", "integer"),
                "privateListId": ("query", "integer"),
                "includeArchived": ("query", "boolean"),
                "cursor": ("query", "string"),
                "limit": ("query", "integer"),
            },
        )
        self.assertEqual(
            params("/inv-mgr/v1/audit-logs"),
            {
                "locationId": ("query", "integer"),
                "productId": ("query", "integer"),
                "fromDate": ("query", "string"),
                "toDate": ("query", "string"),
                "cursor": ("query", "string"),
                "limit": ("query", "integer"),
            },
        )

    def test_examples_match_the_public_shapes(self):
        schema = self.schema()
        hit = {**HIT_PUBLIC, "product": {**HIT_PUBLIC["product"], "sdsId": 1}}

        for path, item in (
            ("/inv-mgr/v1/restricted-list-hits", hit),
            ("/inv-mgr/v1/audit-logs", _public_entry()),
        ):
            with self.subTest(path=path):
                content = schema["paths"][path]["get"]["responses"]["200"][
                    "content"
                ]["application/json"]
                example = content["example"]
                self.assertEqual(
                    set(example),
                    {"items", "totalCount", "hasMore", "nextCursor"},
                )
                for row in example["items"]:
                    self.assertEqual(set(row), set(item))
                    for name, value in item.items():
                        if isinstance(value, dict):
                            self.assertEqual(set(row[name]), set(value))
                ref = content["schema"]["$ref"].rsplit("/", 1)[-1]
                self.assertIn(ref, schema["components"]["schemas"])

    def test_change_values_are_a_closed_union(self):
        components = self.schema()["components"]["schemas"]

        change = components["AuditChangeSchema"]["properties"]
        for side in ("old", "new"):
            with self.subTest(side=side):
                kinds = change[side]["anyOf"]
                types = {kind.get("type") for kind in kinds}
                refs = {
                    kind["$ref"].rsplit("/", 1)[-1]
                    for kind in kinds
                    if "$ref" in kind
                }
                self.assertTrue({"boolean", "integer", "string"} <= types)
                self.assertEqual(
                    refs, {"AuditLocationRefSchema", "AuditSdsRefSchema"}
                )
        self.assertEqual(
            set(components["AuditSdsRefSchema"]["properties"]),
            {"sdsId", "productName", "supplier"},
        )
        self.assertEqual(
            components["AuditSdsRefSchema"]["properties"]["sdsId"]["type"],
            "string",
        )
        self.assertEqual(
            set(components["AuditLocationRefSchema"]["properties"]),
            {"id", "name"},
        )
        self.assertEqual(
            set(components["UserRefSchema"]["properties"]), {"id", "name"}
        )
