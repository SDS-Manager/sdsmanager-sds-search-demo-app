"""Contract tests of the INV MGR API risk assessments and substitutions
(DIMA-11408, slice 4d): GET /risk-assessments, /risk-assessments/{id},
/substitutions and /substitutions/{id}.

The upstream fixtures follow the plan section "sdsadmin responses (slice
4d)" and sdsadmin's inv_mgr_api/risk_assessments.py and substitutions.py.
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
RISK_SDS = 285391
COMPANY_SDS = 296617
OLD_SDS = 391277
NEW_SDS = 418861
SDS_INTEGERS = (RISK_SDS, COMPANY_SDS, OLD_SDS, NEW_SDS)

OWNER = {"id": 77, "name": "Olga Owner"}
APPROVER = {"id": 78, "name": "Ann Approver"}
RESPONSIBLE = {"id": 79, "name": "Rita Responsible"}
NONE_LEVEL = {"value": None, "level": None}


def _level(value, level):
    return {"value": value, "level": level}


RISK_UPSTREAM = {
    "id": 3101,
    "sds_id": RISK_SDS,
    "product_name": "Acetone",
    "supplier": "Acme",
    "revision_date": "2025-05-04",
    "status": "approved",
    "is_not_hazardous": False,
    "locations": [
        {
            "location_id": 12,
            "product_id": 9101,
            "safety_risk": 3,
            "environment_risk": 2,
            "safety_storage_risk": 4,
            "environment_storage_risk": None,
        }
    ],
    "highest_risks": {
        "health": {
            "without_ppe": _level(5, "H"),
            "with_ppe": _level(2, "L"),
        },
        "safety": {
            "without_ppe": _level(3, None),
            "with_ppe": NONE_LEVEL,
        },
        "environment": {
            "without_ppe": NONE_LEVEL,
            "with_ppe": NONE_LEVEL,
        },
    },
    "created_by": OWNER,
    "created_date": "2026-01-02",
    "approved_by": APPROVER,
    "approved_date": "2026-02-03",
    "updated_date": "2026-12-12",
}
# Without `sdsId`: a token, checked separately.
RISK_PUBLIC = {
    "id": 3101,
    "productName": "Acetone",
    "supplier": "Acme",
    "revisionDate": "2025-05-04",
    "status": "approved",
    "isNotHazardous": False,
    "locations": [
        {
            "locationId": 12,
            "productId": 9101,
            "safetyRisk": 3,
            "environmentRisk": 2,
            "safetyStorageRisk": 4,
            "environmentStorageRisk": None,
        }
    ],
    "highestRisks": {
        "health": {
            "withoutPpe": _level(5, "H"),
            "withPpe": _level(2, "L"),
        },
        "safety": {
            "withoutPpe": _level(3, None),
            "withPpe": NONE_LEVEL,
        },
        "environment": {
            "withoutPpe": NONE_LEVEL,
            "withPpe": NONE_LEVEL,
        },
    },
    "createdBy": OWNER,
    "createdDate": "2026-01-02",
    "approvedBy": APPROVER,
    "approvedDate": "2026-02-03",
    "updatedDate": "2026-12-12",
}
# A company-level assessment: no location, nobody approved it yet.
COMPANY_RISK_UPSTREAM = {
    **RISK_UPSTREAM,
    "id": 3102,
    "sds_id": COMPANY_SDS,
    "status": "draft",
    "is_not_hazardous": True,
    "locations": [],
    "highest_risks": {
        name: {"without_ppe": NONE_LEVEL, "with_ppe": NONE_LEVEL}
        for name in ("health", "safety", "environment")
    },
    "approved_by": None,
    "approved_date": None,
}
COMPANY_RISK_PUBLIC = {
    **RISK_PUBLIC,
    "id": 3102,
    "status": "draft",
    "isNotHazardous": True,
    "locations": [],
    "highestRisks": {
        name: {"withoutPpe": NONE_LEVEL, "withPpe": NONE_LEVEL}
        for name in ("health", "safety", "environment")
    },
    "approvedBy": None,
    "approvedDate": None,
}
PPE_UPSTREAM = {
    "id": 14,
    "name": "Safety goggles",
    "category": "eye_protection",
    "type": "ppe",
    "code": "EYE-1",
}
RISK_DETAIL_UPSTREAM = {
    **RISK_UPSTREAM,
    "probability_of_event": 4,
    "severity_of_harm": 2,
    "frequency": 5,
    "persons_at_risk": ["employees_in_general", "user_of_the_substance"],
    "substance_forms": ["Liquid"],
    "used_for": "Cleaning agent",
    "storage_requirements": "Keep container tightly closed.",
    "precautions_for_safe_handling": "Avoid contact with eyes.",
    "restriction_on_use": None,
    "transportation_requirements": "UN1090",
    "disposal": "Dispose of as hazardous waste.",
    "hazard_and_precautionary_statements": "H225, H319, H336",
    "hazards": [
        {
            "hazard_type": "eyes",
            "risk_without_ppe": _level(5, "H"),
            "risk_with_ppe": _level(2, "L"),
            "ppe": [PPE_UPSTREAM],
        },
        {
            "hazard_type": "flamable",
            "risk_without_ppe": _level(4, None),
            "risk_with_ppe": NONE_LEVEL,
            "ppe": [],
        },
    ],
}
RISK_DETAIL_PUBLIC = {
    "usageInfo": None,
    "substitution": None,
    "isBasedOnMeasuredExposureData": None,
    "measuredIn": None,
    "measuredExposureData": None,
    "measuredExposureDataWithPpe": None,
    "oel": None,
    "stOel": None,
    "durationOfWholeWorkdayMinutes": None,
    "durationWorkOperationSumMinutes": None,
    "durationPeriodStOelSingleOperationMinutes": None,
    "classificationOfDuration": None,
    **RISK_PUBLIC,
    "probabilityOfEvent": 4,
    "severityOfHarm": 2,
    "frequency": 5,
    "personsAtRisk": ["employees_in_general", "user_of_the_substance"],
    "substanceForms": ["Liquid"],
    "usedFor": "Cleaning agent",
    "storageRequirements": "Keep container tightly closed.",
    "precautionsForSafeHandling": "Avoid contact with eyes.",
    "restrictionOnUse": None,
    "transportationRequirements": "UN1090",
    "disposal": "Dispose of as hazardous waste.",
    "hazardAndPrecautionaryStatements": "H225, H319, H336",
    "hazards": [
        {
            "description": None, "comment": None,
            "hazardType": "eyes",
            "riskWithoutPpe": _level(5, "H"),
            "riskWithPpe": _level(2, "L"),
            "ppe": [PPE_UPSTREAM],
        },
        {
            "description": None, "comment": None,
            "hazardType": "flamable",
            "riskWithoutPpe": _level(4, None),
            "riskWithPpe": NONE_LEVEL,
            "ppe": [],
        },
    ],
}

SUBSTITUTION_UPSTREAM = {
    "id": 401,
    "status": "consult",
    "type": "substitution",
    "substituted_product": {
        "id": 9101,
        "sds_id": OLD_SDS,
        "product_name": "Acetone",
        "supplier": "Acme",
        "location_id": 12,
        "is_archived": False,
    },
    "replacement_product": {
        "id": 9150,
        "sds_id": NEW_SDS,
        "product_name": "Ethyl lactate",
        "supplier": "Green",
        "location_id": 14,
        "is_archived": False,
    },
    "responsible": RESPONSIBLE,
    "created_by": OWNER,
    "approver": APPROVER,
    "due_date": "2026-06-30",
    "comment": "Less toxic option",
    "trigger_note": "Contains a CMR",
    "trigger_rules": ["A", "C"],
    "trigger_action": "must_assess",
    "trigger_score": 87,
    "cancel_reason": None,
    "archive_substituted_product": True,
    "approval": {
        "requested_status": "substitution_completed",
        "decision": "approved",
        "requested_by": RESPONSIBLE,
        "requested_at": "2026-03-01T09:00:00Z",
        "decided_by": APPROVER,
        "decided_at": "2026-03-02T10:00:00Z",
    },
    "created_at": "2026-02-20T08:00:00Z",
    "updated_at": "2026-03-02T10:00:00Z",
}
# Without the two `sdsId`: tokens, checked separately.
SUBSTITUTION_PUBLIC = {
    "id": 401,
    "status": "consult",
    "type": "substitution",
    "substitutedProduct": {
        "id": 9101,
        "productName": "Acetone",
        "supplier": "Acme",
        "locationId": 12,
        "isArchived": False,
    },
    "replacementProduct": {
        "id": 9150,
        "productName": "Ethyl lactate",
        "supplier": "Green",
        "locationId": 14,
        "isArchived": False,
    },
    "responsible": RESPONSIBLE,
    "createdBy": OWNER,
    "approver": APPROVER,
    "dueDate": "2026-06-30",
    "comment": "Less toxic option",
    "triggerNote": "Contains a CMR",
    "triggerRules": ["A", "C"],
    "triggerAction": "must_assess",
    "triggerScore": 87,
    "cancelReason": None,
    "archiveSubstitutedProduct": True,
    "approval": {
        "requestedStatus": "substitution_completed",
        "decision": "approved",
        "requestedBy": RESPONSIBLE,
        "requestedAt": "2026-03-01T09:00:00Z",
        "decidedBy": APPROVER,
        "decidedAt": "2026-03-02T10:00:00Z",
    },
    "createdAt": "2026-02-20T08:00:00Z",
    "updatedAt": "2026-03-02T10:00:00Z",
}
# An elimination, cancelled, the replacement not readable, no approval,
# an old row without times.
ELIMINATION_UPSTREAM = {
    **SUBSTITUTION_UPSTREAM,
    "id": 402,
    "status": "cancelled",
    "type": "elimination",
    "substituted_product": {
        **SUBSTITUTION_UPSTREAM["substituted_product"],
        "is_archived": True,
    },
    "replacement_product": None,
    "responsible": None,
    "approver": None,
    "due_date": None,
    "comment": None,
    "trigger_note": None,
    "trigger_rules": [],
    "trigger_action": None,
    "trigger_score": 41.5,
    "cancel_reason": "No longer used",
    "archive_substituted_product": False,
    "approval": None,
    "created_at": None,
    "updated_at": None,
}
ELIMINATION_PUBLIC = {
    **SUBSTITUTION_PUBLIC,
    "id": 402,
    "status": "cancelled",
    "type": "elimination",
    "substitutedProduct": {
        **SUBSTITUTION_PUBLIC["substitutedProduct"],
        "isArchived": True,
    },
    "replacementProduct": None,
    "responsible": None,
    "approver": None,
    "dueDate": None,
    "comment": None,
    "triggerNote": None,
    "triggerRules": [],
    "triggerAction": None,
    "triggerScore": 41.5,
    "cancelReason": "No longer used",
    "archiveSubstitutedProduct": False,
    "approval": None,
    "createdAt": None,
    "updatedAt": None,
}

LIST_ROUTES = {
    "risk-assessments": "risk-assessments/",
    "substitutions": "substitutions/",
}
DETAIL_ROUTES = {
    "risk-assessments/3101": "risk-assessments/3101/",
    "substitutions/401": "substitutions/401/",
}
ID_ROUTES = ("risk-assessments/{}", "substitutions/{}")
LIST_PARAMS = {
    "locationId": "location_id",
    "productId": "product_id",
    "cursor": "cursor",
    "limit": "limit",
}
PARAM_VALUES = {
    "locationId": "12",
    "productId": "9101",
    "cursor": "eyJrIjozMTAxfQ:1tX:Ab",
    "limit": "50",
}
# A 200 upstream body per public path.
OK_BODIES = {
    "risk-assessments": _page(RISK_UPSTREAM),
    "risk-assessments/3101": RISK_DETAIL_UPSTREAM,
    "substitutions": _page(SUBSTITUTION_UPSTREAM),
    "substitutions/401": SUBSTITUTION_UPSTREAM,
}
ROUTES = tuple(OK_BODIES)
SCOPES = {
    "risk-assessments": "risk_assessments:read",
    "risk-assessments/3101": "risk_assessments:read",
    "substitutions": "substitution:read",
    "substitutions/401": "substitution:read",
}

# Planted at every nesting level: none may reach the client.
EMAIL = "olga@example.test"
MEDIA = "/media/avatars/olga.png"
URL = "https://files.example.test/report.pdf"
INVENTED = "brand_new_upstream_field"
PLANTED = {
    INVENTED: "x",
    "email": EMAIL,
    "avatar": MEDIA,
    "pdf_url": URL,
}
PLANTED_TEXTS = (INVENTED, EMAIL, "@", MEDIA, "/media/", URL, "https://")


def _planted(value):
    return {**value, **PLANTED} if isinstance(value, dict) else value


class RiskSubstitutionTestCase(lists.ListRouteTestCase):
    def assert_no_sds_integer(self, response):
        for number in SDS_INTEGERS:
            self.assertNotIn(str(number), response.text)

    def assert_nothing_planted(self, response):
        for text in PLANTED_TEXTS:
            self.assertNotIn(text, response.text)

    def answer(self, path, body, params=None):
        self.stub_upstream(httpx.Response(200, json=body))
        response = self.get(path, params)
        self.assertEqual(response.status_code, 200)
        self.assert_no_sds_integer(response)
        return response


class ForwardingTest(RiskSubstitutionTestCase):
    def test_every_list_parameter_is_renamed(self):
        for path, upstream_path in LIST_ROUTES.items():
            with self.subTest(path=path):
                stub = self.stub_upstream(httpx.Response(200, json=_page()))

                with self.with_secret():
                    response = self.get(path, PARAM_VALUES)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(stub.requests), 1)
                self.assert_upstream(
                    stub.requests[0],
                    "GET",
                    upstream_path,
                    {
                        LIST_PARAMS[name]: value
                        for name, value in PARAM_VALUES.items()
                    },
                )

    def test_no_parameter_forwards_none(self):
        for path, upstream_path in {**LIST_ROUTES, **DETAIL_ROUTES}.items():
            with self.subTest(path=path):
                stub = self.stub_upstream(
                    httpx.Response(200, json=OK_BODIES[path])
                )

                with self.with_secret():
                    self.get(path)

                self.assert_upstream(stub.requests[0], "GET", upstream_path)

    def test_values_are_forwarded_as_sent_and_upstream_judges_them(self):
        for path in LIST_ROUTES:
            for public, value in (
                ("locationId", "abc"),
                ("productId", "1.5"),
                ("limit", "0"),
                ("cursor", "forged"),
            ):
                upstream_name = LIST_PARAMS[public]
                with self.subTest(path=path, public=public):
                    stub = self.stub_upstream(
                        httpx.Response(
                            400,
                            json=_envelope(
                                "INV_MGR_API_INVALID_REQUEST",
                                field=upstream_name,
                            ),
                        )
                    )

                    response = self.get(path, {public: value})

                    self.assertEqual(
                        dict(stub.requests[0].url.params),
                        {upstream_name: value},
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

    def test_unknown_and_snake_case_parameters_are_400_without_call(self):
        for path in ROUTES:
            names = ["location_id", "product_id", "unknownStatus", "page", "sdsId"]
            if "/" in path:
                names += ["locationId", "cursor", "limit"]
            else:
                names += ["updatedAfter", "updated_after"]
            for name in names:
                with self.subTest(path=path, name=name):
                    stub = self.stub_upstream()

                    response = self.get(path, {name: "1"})

                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        response.json(),
                        {
                            "message": "INVALID_REQUEST",
                            "details": {"field": name},
                        },
                    )
                    self.assertEqual(stub.requests, [])

    def test_repeated_parameter_is_400_without_call(self):
        for path in LIST_ROUTES:
            for name, value in PARAM_VALUES.items():
                with self.subTest(path=path, name=name):
                    stub = self.stub_upstream()

                    response = self.get(path, [(name, value), (name, value)])

                    self.assertEqual(
                        response.json(),
                        {
                            "message": "INVALID_REQUEST",
                            "details": {"field": name},
                        },
                    )
                    self.assertEqual(stub.requests, [])

    def test_only_the_integer_goes_into_the_path(self):
        for public, upstream_path in (
            ("risk-assessments/0042", "risk-assessments/42/"),
            ("substitutions/0042", "substitutions/42/"),
        ):
            with self.subTest(path=public):
                body = (
                    RISK_DETAIL_UPSTREAM
                    if public.startswith("risk")
                    else SUBSTITUTION_UPSTREAM
                )
                stub = self.stub_upstream(httpx.Response(200, json=body))

                with self.with_secret():
                    self.get(public)

                self.assert_upstream(stub.requests[0], "GET", upstream_path)

    def test_trailing_slash_is_served_not_redirected(self):
        for path in ROUTES:
            with self.subTest(path=path):
                stub = self.stub_upstream(
                    httpx.Response(200, json=OK_BODIES[path])
                )

                response = self.get(path + "/")

                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(stub.requests), 1)


class PathIdTest(RiskSubstitutionTestCase):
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
        for number, template in enumerate(ID_ROUTES):
            path = template.format("abc")
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.client.get(
                    f"/inv-mgr/v1/{path}",
                    headers={"X-Real-IP": f"192.0.2.{80 + number}"},
                )

                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["message"], "KEY_MISSING")
                self.assertEqual(stub.requests, [])

    def test_unknown_parameter_is_named_before_a_bad_path_id(self):
        for template in ID_ROUTES:
            path = template.format("abc")
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.get(path, {"typo": "1"})

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["details"], {"field": "typo"})
                self.assertEqual(stub.requests, [])

    def test_id_too_long_for_upstream_is_its_plain_404(self):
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
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(
                        response.json(),
                        {"message": "ID_NOT_FOUND", "details": {}},
                    )
                    self.assertNotIn(LEAK, response.text)


class RiskAssessmentResponseTest(RiskSubstitutionTestCase):
    def test_list_exact_public_body_with_opaque_sds_ids(self):
        response = self.answer(
            "risk-assessments", _page(RISK_UPSTREAM, COMPANY_RISK_UPSTREAM)
        )

        body = response.json()
        tokens = [item.pop("sdsId") for item in body["items"]]
        self.assertEqual([_sds_id(t) for t in tokens], [RISK_SDS, COMPANY_SDS])
        self.assertEqual(
            body, _public_page(RISK_PUBLIC, COMPANY_RISK_PUBLIC, total=2)
        )

    def test_detail_exact_public_body_with_opaque_sds_id(self):
        response = self.answer("risk-assessments/3101", RISK_DETAIL_UPSTREAM)

        body = response.json()
        self.assertEqual(_sds_id(body.pop("sdsId")), RISK_SDS)
        self.assertEqual(body, RISK_DETAIL_PUBLIC)

    def test_list_items_have_no_detail_fields(self):
        response = self.answer("risk-assessments", _page(RISK_DETAIL_UPSTREAM))

        item = response.json()["items"][0]
        item.pop("sdsId")
        self.assertEqual(item, RISK_PUBLIC)
        for name in ("hazards", "usedFor", "probabilityOfEvent"):
            self.assertNotIn(name, item)

    def test_paging_fields_pass(self):
        response = self.answer(
            "risk-assessments",
            _page(
                RISK_UPSTREAM,
                total=9,
                has_more=True,
                next_cursor="eyJrIjozMTAxfQ:1tX:Ab",
            ),
            {"limit": "1"},
        )

        body = response.json()
        self.assertEqual(body["totalCount"], 9)
        self.assertTrue(body["hasMore"])
        self.assertEqual(body["nextCursor"], "eyJrIjozMTAxfQ:1tX:Ab")

    def test_other_ids_stay_integers(self):
        response = self.answer("risk-assessments/3101", RISK_DETAIL_UPSTREAM)

        body = response.json()
        self.assertEqual(body["id"], 3101)
        self.assertEqual(body["locations"][0]["locationId"], 12)
        self.assertEqual(body["locations"][0]["productId"], 9101)
        self.assertEqual(body["createdBy"]["id"], 77)
        self.assertEqual(body["approvedBy"]["id"], 78)
        self.assertEqual(body["hazards"][0]["ppe"][0]["id"], 14)
        self.assertIsInstance(body["sdsId"], str)

    def test_planted_fields_are_dropped_at_every_level(self):
        detail = copy.deepcopy(RISK_DETAIL_UPSTREAM)
        detail.update(PLANTED)
        detail["usage_info"] = "Paint mixing"
        detail["measured_exposure_data"] = 12.5
        detail["other_sds"] = [OLD_SDS]
        detail["coshh_pdf_url"] = URL
        detail["locations"] = [_planted(row) for row in detail["locations"]]
        detail["highest_risks"] = _planted(
            {
                name: _planted(
                    {side: _planted(level) for side, level in pair.items()}
                )
                for name, pair in detail["highest_risks"].items()
            }
        )
        detail["created_by"] = _planted(detail["created_by"])
        detail["approved_by"] = _planted(detail["approved_by"])
        detail["hazards"] = [
            {
                **_planted(hazard),
                "description": "Eye contact",
                "risk_without_ppe": _planted(hazard["risk_without_ppe"]),
                "risk_with_ppe": _planted(hazard["risk_with_ppe"]),
                "ppe": [
                    {**_planted(ppe), "link_ppe_icon": MEDIA}
                    for ppe in hazard["ppe"]
                ],
            }
            for hazard in detail["hazards"]
        ]
        list_item = {
            key: value
            for key, value in detail.items()
            if key in RISK_UPSTREAM or key in PLANTED
        }

        for path, body, public in (
            ("risk-assessments/3101", detail, {
                **RISK_DETAIL_PUBLIC, "usageInfo": "Paint mixing", "measuredExposureData": 12.5,
                "hazards": [{**hazard, "description": "Eye contact"} for hazard in RISK_DETAIL_PUBLIC["hazards"]],
            }),
            ("risk-assessments", _page(list_item), _public_page(RISK_PUBLIC)),
        ):
            with self.subTest(path=path):
                response = self.answer(path, body)

                answer = response.json()
                item = answer["items"][0] if "items" in answer else answer
                item.pop("sdsId")
                self.assertEqual(answer, public)
                self.assert_nothing_planted(response)

    def test_values_of_an_unexpected_type_are_null_not_503(self):
        odd = {
            "id": "3101",
            "sds_id": str(RISK_SDS),
            "product_name": 12,
            "supplier": {"name": "Acme"},
            "revision_date": 20250504,
            "status": ["approved"],
            "is_not_hazardous": "false",
            "locations": [
                {
                    "location_id": "12",
                    "product_id": True,
                    "safety_risk": 3.5,
                    "environment_risk": "2",
                    "safety_storage_risk": None,
                    "environment_storage_risk": [4],
                },
                "not an object",
                RISK_SDS,
            ],
            "highest_risks": {
                "health": "high",
                "safety": {"without_ppe": [5], "with_ppe": RISK_SDS},
                "environment": {"without_ppe": {"value": "5", "level": 5}},
            },
            "created_by": {"id": "77", "name": "Olga"},
            "approved_by": {"id": 78, "name": {"first": "Ann"}},
            "created_date": None,
            "approved_date": False,
            "updated_date": {},
            "probability_of_event": "4",
            "severity_of_harm": 2.0,
            "frequency": "5",
            "persons_at_risk": "public",
            "substance_forms": ["Liquid", 3, None, {"form": "Gas"}],
            "used_for": ["x"],
            "disposal": RISK_SDS,
            "hazards": [
                {
                    "hazard_type": 3,
                    "risk_without_ppe": "H",
                    "risk_with_ppe": {"value": True, "level": "LL"},
                    "ppe": [{"id": "14", "name": 5}, "goggles", None],
                },
                [RISK_SDS],
            ],
        }

        response = self.answer("risk-assessments/3101", odd)

        body = response.json()
        self.assertIsNone(body["id"])
        self.assertIsNone(body["sdsId"])
        for name in (
            "productName",
            "supplier",
            "revisionDate",
            "status",
            "isNotHazardous",
            "createdBy",
            "createdDate",
            "approvedDate",
            "updatedDate",
            "probabilityOfEvent",
            "severityOfHarm",
            "frequency",
            "personsAtRisk",
            "usedFor",
            "disposal",
            "storageRequirements",
        ):
            with self.subTest(name=name):
                self.assertIsNone(body[name])
        self.assertEqual(
            body["locations"],
            [
                {
                    "locationId": None,
                    "productId": None,
                    "safetyRisk": None,
                    "environmentRisk": None,
                    "safetyStorageRisk": None,
                    "environmentStorageRisk": None,
                }
            ],
        )
        self.assertEqual(
            body["highestRisks"],
            {
                "health": None,
                "safety": {"withoutPpe": None, "withPpe": None},
                "environment": {"withoutPpe": NONE_LEVEL, "withPpe": None},
            },
        )
        self.assertEqual(body["approvedBy"], {"id": 78, "name": None})
        self.assertEqual(body["substanceForms"], ["Liquid"])
        self.assertEqual(
            body["hazards"],
            [
                {
                    "description": None, "comment": None,
            "hazardType": None,
                    "riskWithoutPpe": None,
                    "riskWithPpe": {"value": None, "level": "LL"},
                    "ppe": [
                        {
                            "id": None,
                            "name": None,
                            "category": None,
                            "type": None,
                            "code": None,
                        }
                    ],
                }
            ],
        )

    def test_whole_parts_of_an_unexpected_type_are_null(self):
        odd = {
            **RISK_DETAIL_UPSTREAM,
            "locations": {"location_id": 12},
            "highest_risks": [RISK_SDS],
            "approved_by": "Ann Approver",
            "hazards": "eyes",
        }

        response = self.answer("risk-assessments/3101", odd)

        body = response.json()
        for name in ("locations", "highestRisks", "approvedBy", "hazards"):
            with self.subTest(name=name):
                self.assertIsNone(body[name])

    def test_missing_fields_are_null(self):
        response = self.answer("risk-assessments", _page({"id": 3101}))

        item = response.json()["items"][0]
        self.assertEqual(item["id"], 3101)
        self.assertEqual({v for k, v in item.items() if k != "id"}, {None})
        self.assertEqual(set(item), set(RISK_PUBLIC) | {"sdsId"})

    def test_user_is_id_and_name_only(self):
        item = copy.deepcopy(RISK_UPSTREAM)
        item["created_by"] = {
            **OWNER,
            "email": EMAIL,
            "first_name": "Olga",
            "last_login": "2026-01-01",
            "role": "owner",
        }

        response = self.answer("risk-assessments", _page(item))

        self.assertEqual(response.json()["items"][0]["createdBy"], OWNER)
        self.assertNotIn("@", response.text)
        self.assertNotIn("last", response.text.replace("Last", ""))

    def test_sds_id_that_is_not_a_positive_integer_is_null(self):
        for value in (0, -5, True, "abc", str(RISK_SDS), [RISK_SDS], None):
            with self.subTest(value=value):
                response = self.answer(
                    "risk-assessments",
                    _page({**RISK_UPSTREAM, "sds_id": value}),
                )

                self.assertIsNone(response.json()["items"][0]["sdsId"])

    def test_tokens_differ_between_responses(self):
        first = self.answer("risk-assessments/3101", RISK_DETAIL_UPSTREAM)
        second = self.answer("risk-assessments/3101", RISK_DETAIL_UPSTREAM)

        a, b = first.json()["sdsId"], second.json()["sdsId"]
        self.assertNotEqual(a, b)
        self.assertEqual(_sds_id(a), _sds_id(b))

    def test_unknown_status_and_values_pass_as_strings(self):
        response = self.answer(
            "risk-assessments/3101",
            {
                **RISK_DETAIL_UPSTREAM,
                "status": "something_new",
                "hazards": [
                    {
                        "hazard_type": "new_hazard",
                        "risk_without_ppe": _level(7, "XX"),
                        "risk_with_ppe": NONE_LEVEL,
                        "ppe": [{**PPE_UPSTREAM, "category": "new_cat"}],
                    }
                ],
            },
        )

        body = response.json()
        self.assertEqual(body["status"], "something_new")
        self.assertEqual(body["hazards"][0]["hazardType"], "new_hazard")
        self.assertEqual(body["hazards"][0]["riskWithoutPpe"], _level(7, "XX"))
        self.assertEqual(body["hazards"][0]["ppe"][0]["category"], "new_cat")

    def test_a_broken_envelope_is_503_without_text(self):
        for body in ({"items": "x"}, [LEAK], _page(LEAK)):
            with self.subTest(body=str(body)[:30]):
                self.stub_upstream(httpx.Response(200, json=body))

                response = self.get("risk-assessments")

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json(), {"message": "UNAVAILABLE", "details": {}}
                )

    def test_a_detail_that_is_not_an_object_is_503(self):
        self.stub_upstream(httpx.Response(200, json=[LEAK]))

        response = self.get("risk-assessments/3101")

        self.assertEqual(response.status_code, 503)
        self.assertNotIn(LEAK, response.text)


class SubstitutionResponseTest(RiskSubstitutionTestCase):
    def tokens(self, item):
        return [
            item[side].pop("sdsId") if item[side] else None
            for side in ("substitutedProduct", "replacementProduct")
        ]

    def test_list_exact_public_body_with_opaque_sds_ids(self):
        response = self.answer(
            "substitutions",
            _page(SUBSTITUTION_UPSTREAM, ELIMINATION_UPSTREAM),
        )

        body = response.json()
        first, second = (self.tokens(item) for item in body["items"])
        self.assertEqual([_sds_id(t) for t in first], [OLD_SDS, NEW_SDS])
        self.assertEqual(_sds_id(second[0]), OLD_SDS)
        self.assertIsNone(second[1])
        self.assertEqual(
            body,
            _public_page(SUBSTITUTION_PUBLIC, ELIMINATION_PUBLIC, total=2),
        )

    def test_detail_exact_public_body_with_opaque_sds_ids(self):
        response = self.answer("substitutions/401", SUBSTITUTION_UPSTREAM)

        body = response.json()
        tokens = self.tokens(body)
        self.assertEqual([_sds_id(t) for t in tokens], [OLD_SDS, NEW_SDS])
        self.assertEqual(body, SUBSTITUTION_PUBLIC)

    def test_paging_fields_pass(self):
        response = self.answer(
            "substitutions",
            _page(
                SUBSTITUTION_UPSTREAM,
                total=40,
                has_more=True,
                next_cursor="c-next",
            ),
        )

        body = response.json()
        self.assertEqual(body["totalCount"], 40)
        self.assertTrue(body["hasMore"])
        self.assertEqual(body["nextCursor"], "c-next")

    def test_other_ids_stay_integers(self):
        response = self.answer("substitutions/401", SUBSTITUTION_UPSTREAM)

        body = response.json()
        self.assertEqual(body["id"], 401)
        self.assertEqual(body["substitutedProduct"]["id"], 9101)
        self.assertEqual(body["substitutedProduct"]["locationId"], 12)
        self.assertEqual(body["replacementProduct"]["id"], 9150)
        for name in ("responsible", "createdBy", "approver"):
            self.assertIsInstance(body[name]["id"], int)
        self.assertEqual(body["approval"]["requestedBy"]["id"], 79)

    def test_planted_fields_are_dropped_at_every_level(self):
        item = copy.deepcopy(SUBSTITUTION_UPSTREAM)
        item.update(PLANTED)
        item["trigger_reasons"] = {"sds_id": NEW_SDS, "reasons": [EMAIL]}
        item["archive_item_ids"] = [OLD_SDS]
        item["sds_info"] = {"sds_pdf_url": URL}
        for side in ("substituted_product", "replacement_product"):
            item[side] = {
                **_planted(item[side]),
                "linked_sds_pdf_id": NEW_SDS,
            }
        for name in ("responsible", "created_by", "approver"):
            item[name] = _planted(item[name])
        item["approval"] = {
            **_planted(item["approval"]),
            "request_comment": EMAIL,
            "requested_by": _planted(item["approval"]["requested_by"]),
            "decided_by": _planted(item["approval"]["decided_by"]),
        }

        for path, body in (
            ("substitutions/401", item),
            ("substitutions", _page(item)),
        ):
            with self.subTest(path=path):
                response = self.answer(path, body)

                answer = response.json()
                public = answer["items"][0] if "items" in answer else answer
                self.tokens(public)
                self.assertEqual(public, SUBSTITUTION_PUBLIC)
                self.assert_nothing_planted(response)

    def test_values_of_an_unexpected_type_are_null_not_503(self):
        odd = {
            "id": 401.0,
            "status": 3,
            "type": None,
            "substituted_product": {
                "id": "9101",
                "sds_id": str(OLD_SDS),
                "product_name": ["Acetone"],
                "supplier": 5,
                "location_id": "12",
                "is_archived": "false",
            },
            "replacement_product": "Ethyl lactate",
            "responsible": {"id": True, "name": "Rita"},
            "created_by": [OWNER],
            "approver": 78,
            "due_date": 20260630,
            "comment": {"text": EMAIL},
            "trigger_note": ["x"],
            "trigger_rules": "A",
            "trigger_action": 1,
            "trigger_score": "87",
            "cancel_reason": False,
            "archive_substituted_product": 1,
            "approval": {
                "requested_status": ["x"],
                "decision": None,
                "requested_by": {"id": "79"},
                "requested_at": 1700000000,
                "decided_by": None,
                "decided_at": {},
            },
            "created_at": 5,
            "updated_at": [],
        }

        response = self.answer("substitutions/401", odd)

        body = response.json()
        self.assertEqual(
            body["substitutedProduct"],
            {
                "id": None,
                "sdsId": None,
                "productName": None,
                "supplier": None,
                "locationId": None,
                "isArchived": None,
            },
        )
        self.assertEqual(
            body["approval"],
            {
                "requestedStatus": None,
                "decision": None,
                "requestedBy": None,
                "requestedAt": None,
                "decidedBy": None,
                "decidedAt": None,
            },
        )
        for name, value in body.items():
            if name in ("substitutedProduct", "approval"):
                continue
            with self.subTest(name=name):
                self.assertIsNone(value)

    def test_trigger_rules_keep_only_text(self):
        response = self.answer(
            "substitutions/401",
            {**SUBSTITUTION_UPSTREAM, "trigger_rules": ["A", 3, None, {}]},
        )

        self.assertEqual(response.json()["triggerRules"], ["A"])

    def test_unreadable_replacement_stays_null(self):
        response = self.answer("substitutions/402", ELIMINATION_UPSTREAM)

        body = response.json()
        self.assertIsNone(body["replacementProduct"])
        self.assertTrue(body["substitutedProduct"]["isArchived"])

    def test_unknown_status_passes_as_a_string(self):
        response = self.answer(
            "substitutions/401",
            {**SUBSTITUTION_UPSTREAM, "status": "something_new"},
        )

        self.assertEqual(response.json()["status"], "something_new")


class NoSdsIntegerTest(RiskSubstitutionTestCase):
    def test_no_fixture_sds_integer_in_any_public_body(self):
        # Every route, with the SDS integers also where another type or no
        # field is expected: none reaches the client in any form.
        planted = {"linked_sds_pdf_id": NEW_SDS, "sds": OLD_SDS}
        risk = {
            **RISK_DETAIL_UPSTREAM,
            **planted,
            "product_name": RISK_SDS,
            "locations": [
                {**RISK_UPSTREAM["locations"][0], "sds_id": COMPANY_SDS}
            ],
        }
        substitution = {
            **SUBSTITUTION_UPSTREAM,
            **planted,
            "trigger_rules": [OLD_SDS, NEW_SDS],
            "trigger_score": None,
            "approval": {**SUBSTITUTION_UPSTREAM["approval"], "sds_id": 1},
        }
        for path, body in (
            ("risk-assessments", _page(risk, COMPANY_RISK_UPSTREAM)),
            ("risk-assessments/3101", risk),
            ("substitutions", _page(substitution, ELIMINATION_UPSTREAM)),
            ("substitutions/401", substitution),
        ):
            with self.subTest(path=path):
                self.answer(path, body)


class ErrorTest(RiskSubstitutionTestCase):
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
            ("risk-assessments/3101", None, [3101], [3101]),
            ("substitutions/401", None, [401], [401]),
            ("substitutions/0401", None, [401], [401]),
            ("risk-assessments", {"locationId": "12"}, [12], [12]),
            ("risk-assessments", {"productId": "9101"}, [9101], [9101]),
            ("substitutions", {"locationId": "012"}, [12], [12]),
            ("substitutions", {"productId": "9101"}, [9101], [9101]),
            # An id the client did not send is never named.
            ("risk-assessments/3101", None, [3101, RISK_SDS], [3101]),
            ("risk-assessments/3101", None, [RISK_SDS], None),
            ("substitutions", {"productId": "9101"}, [OLD_SDS], None),
            ("substitutions", None, [12], None),
            ("risk-assessments", {"locationId": "12"}, ["12"], None),
            ("substitutions/401", None, [True], None),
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
                self.assert_no_sds_integer(response)

    def test_invalid_request_field_is_camel_case(self):
        for path in LIST_ROUTES:
            for field, public in (
                ("location_id", "locationId"),
                ("product_id", "productId"),
                ("cursor", "cursor"),
                ("limit", "limit"),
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
        for path in LIST_ROUTES:
            with self.subTest(path=path):
                response = self.error(
                    path,
                    400,
                    _envelope(
                        "INV_MGR_API_LIMIT_TOO_HIGH", field="limit", max=200
                    ),
                )

                self.assertEqual(
                    response.json(),
                    {
                        "message": "LIMIT_TOO_HIGH",
                        "details": {"field": "limit", "max": 200},
                    },
                )

    def test_scope_required_names_the_scope(self):
        for path, scope in SCOPES.items():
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

    def test_feature_not_in_plan_or_role_is_403_forbidden(self):
        for response in self.each_route(
            403, _envelope("DEFAULT_NOT_PERMISSION")
        ):
            self.assertEqual(response.status_code, 403)
            self.assertEqual(
                response.json(), {"message": "FORBIDDEN", "details": {}}
            )

    def test_trial_without_the_api_is_plan_required(self):
        self.ip = "198.51.100.142"
        for response in self.each_route(
            403, _envelope("MCP_TRIAL_NOT_INCLUDED")
        ):
            self.assertEqual(
                response.json(), {"message": "PLAN_REQUIRED", "details": {}}
            )

    def test_rate_limited_passes_retry_after(self):
        for response in self.each_route(
            429,
            _envelope("INV_MGR_API_RATE_LIMITED", limit="key_minute"),
            headers={"Retry-After": "7"},
        ):
            self.assertEqual(response.status_code, 429)
            self.assertEqual(
                response.json(),
                {
                    "message": "RATE_LIMITED",
                    "details": {"limit": "key_minute"},
                },
            )
            self.assertEqual(response.headers.get("Retry-After"), "7")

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


class KeyGuardTest(RiskSubstitutionTestCase):
    ip = "203.0.113.147"

    def limit(self):
        return int(settings.INV_MGR_FAILED_KEY_RATE_LIMIT.split("/")[0])

    def test_key_is_checked_before_the_parameters(self):
        for number, path in enumerate(ROUTES):
            with self.subTest(path=path):
                stub = self.stub_upstream()

                response = self.client.get(
                    f"/inv-mgr/v1/{path}",
                    params={"typo": "1"},
                    headers={"X-Real-IP": f"192.0.2.{90 + number}"},
                )

                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["message"], "KEY_MISSING")
                self.assertEqual(stub.requests, [])

    def test_failed_keys_count_on_these_routes(self):
        for number, path in enumerate(ROUTES):
            with self.subTest(path=path):
                self.ip = f"203.0.113.{150 + number}"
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

    def test_feature_refusal_and_business_errors_do_not_count(self):
        # A missing plan feature (403 FORBIDDEN) is an authenticated call:
        # limit + 1 of them, then a working call still goes upstream.
        calls = self.limit() + 1
        for number, (path, status_code, answer) in enumerate(
            (
                ("risk-assessments", 403, "DEFAULT_NOT_PERMISSION"),
                ("risk-assessments/3101", 403, "DEFAULT_NOT_PERMISSION"),
                ("substitutions", 403, "DEFAULT_NOT_PERMISSION"),
                ("substitutions/401", 403, "DEFAULT_NOT_PERMISSION"),
                ("substitutions/401", 404, "INV_MGR_API_NOT_FOUND"),
                ("risk-assessments", 403, "INV_MGR_API_SCOPE_REQUIRED"),
                ("substitutions", 504, "DATABASE_UNAVAILABLE"),
            )
        ):
            with self.subTest(path=path, code=answer):
                self.ip = f"203.0.113.{160 + number}"
                stub = self.stub_upstream(
                    *[
                        httpx.Response(status_code, json=_envelope(answer))
                        for _ in range(calls)
                    ],
                    httpx.Response(200, json=OK_BODIES[path]),
                )

                refusals = [self.get(path) for _ in range(calls)]
                last = self.get(path)

                self.assertNotIn(429, {r.status_code for r in refusals})
                self.assertEqual(last.status_code, 200)
                self.assertEqual(len(stub.requests), calls + 1)


class RiskSubstitutionOpenAPITest(RiskSubstitutionTestCase):
    def schema(self):
        return self.client.get("/openapi.json").json()

    def test_operations_codes_and_descriptions(self):
        paths = self.schema()["paths"]

        risk_texts = (
            "risk_assessments:read",
            "locations where the key's user can read a product",
            "Owner and Admins only",
            "No PDF or file link",
            "Free-text notes and measured exposure values are not included",
            "`FORBIDDEN`",
            "`hazards`",
            "not by this API",
        )
        substitution_texts = (
            "substitution:read",
            "archived products included",
            "`replacementProduct` is null",
            "`assessment_completed`",
            "`in_progress`",
            "`consult`",
            "`substitution_completed`",
            "`cancelled`",
            "`elimination`",
            "`withdrawn`",
            "`FORBIDDEN`",
        )
        for path, codes, texts in (
            ("/inv-mgr/v1/risk-assessments", True, risk_texts),
            ("/inv-mgr/v1/risk-assessments/{id}", False, risk_texts),
            ("/inv-mgr/v1/substitutions", True, substitution_texts),
            ("/inv-mgr/v1/substitutions/{id}", False, substitution_texts),
        ):
            with self.subTest(path=path):
                self.assertEqual(set(paths[path]), {"get"})
                operation = paths[path]["get"]
                self.assertEqual(
                    set(operation["responses"]),
                    {"200", "400", "401", "403", "404", "429", "503"},
                )
                self.assertNotIn("422", operation["responses"])
                self.assertEqual(operation["tags"], ["INV MGR API"])
                self.assertEqual(operation["security"], [{"InvMgrApiKey": []}])
                description = operation["description"]
                for text in texts:
                    self.assertIn(text, description)
                if codes:
                    self.assertIn("`nextCursor`", description)
                self.assertIn(
                    "plan", operation["responses"]["403"]["description"]
                )

    def test_list_description_names_detail_only_fields(self):
        description = self.schema()["paths"]["/inv-mgr/v1/risk-assessments"][
            "get"
        ]["description"]

        for name in ("`hazards`", "`usedFor`", "`probabilityOfEvent`"):
            self.assertIn(name, description)
        self.assertIn("GET /risk-assessments/{id}", description)

    def test_parameters(self):
        paths = self.schema()["paths"]

        def params(path):
            return {
                param["name"]: (param["in"], param["schema"]["type"])
                for param in paths[path]["get"].get("parameters", [])
            }

        expected = {
            "locationId": ("query", "integer"),
            "productId": ("query", "integer"),
            "status": ("query", "string"),
            "cursor": ("query", "string"),
            "limit": ("query", "integer"),
        }
        self.assertEqual(params("/inv-mgr/v1/risk-assessments"), expected)
        self.assertEqual(params("/inv-mgr/v1/substitutions"), expected)
        for path in (
            "/inv-mgr/v1/risk-assessments/{id}",
            "/inv-mgr/v1/substitutions/{id}",
        ):
            self.assertEqual(params(path), {"id": ("path", "integer")})

    def test_examples_match_the_public_shapes(self):
        schema = self.schema()
        risk = {**RISK_PUBLIC, "sdsId": "t"}
        risk_detail = {**RISK_DETAIL_PUBLIC, "sdsId": "t"}
        substitution = {
            **SUBSTITUTION_PUBLIC,
            "substitutedProduct": {
                **SUBSTITUTION_PUBLIC["substitutedProduct"],
                "sdsId": "t",
            },
            "replacementProduct": {
                **SUBSTITUTION_PUBLIC["replacementProduct"],
                "sdsId": "t",
            },
        }

        for path, item, listed in (
            ("/inv-mgr/v1/risk-assessments", risk, True),
            ("/inv-mgr/v1/risk-assessments/{id}", risk_detail, False),
            ("/inv-mgr/v1/substitutions", substitution, True),
            ("/inv-mgr/v1/substitutions/{id}", substitution, False),
        ):
            with self.subTest(path=path):
                content = schema["paths"][path]["get"]["responses"]["200"][
                    "content"
                ]["application/json"]
                example = content["example"]
                if listed:
                    self.assertEqual(
                        set(example),
                        {"items", "totalCount", "hasMore", "nextCursor"},
                    )
                    rows = example["items"]
                else:
                    rows = [example]
                for row in rows:
                    self.assertEqual(set(row), set(item))
                    for name, value in item.items():
                        if isinstance(value, dict):
                            self.assertEqual(set(row[name]), set(value))
                ref = content["schema"]["$ref"].rsplit("/", 1)[-1]
                self.assertIn(ref, schema["components"]["schemas"])

    def test_schemas_are_closed_and_sds_ids_are_strings(self):
        components = self.schema()["components"]["schemas"]

        def props(name):
            return set(components[name]["properties"])

        self.assertEqual(
            props("RiskAssessmentSchema"), set(RISK_PUBLIC) | {"sdsId"}
        )
        self.assertEqual(
            props("RiskAssessmentDetailSchema"),
            set(RISK_DETAIL_PUBLIC) | {"sdsId"},
        )
        self.assertEqual(props("SubstitutionSchema"), set(SUBSTITUTION_PUBLIC))
        self.assertEqual(
            props("SubstitutionProductSchema"),
            set(SUBSTITUTION_PUBLIC["substitutedProduct"]) | {"sdsId"},
        )
        self.assertEqual(
            props("SubstitutionApprovalSchema"),
            set(SUBSTITUTION_PUBLIC["approval"]),
        )
        self.assertEqual(
            props("RiskLocationSchema"), set(RISK_PUBLIC["locations"][0])
        )
        self.assertEqual(props("PpeSchema"), set(PPE_UPSTREAM))
        self.assertEqual(
            props("RiskHazardSchema"),
            set(RISK_DETAIL_PUBLIC["hazards"][0]),
        )
        self.assertEqual(
            props("HighestRisksSchema"), {"health", "safety", "environment"}
        )
        self.assertEqual(props("RiskPairSchema"), {"withoutPpe", "withPpe"})
        self.assertEqual(props("RiskLevelSchema"), {"value", "level"})
        self.assertEqual(props("UserRefSchema"), {"id", "name"})
        for name in ("RiskAssessmentSchema", "SubstitutionProductSchema"):
            self.assertEqual(
                components[name]["properties"]["sdsId"]["type"], "string"
            )
