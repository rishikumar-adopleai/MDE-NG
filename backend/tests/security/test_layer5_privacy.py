import csv
import io
import json
import unittest
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock, patch

from pydantic import SecretStr, ValidationError
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.models import WorkspaceSnapshot
from app.security.ai.runtime import execution_scope
from app.security.documents.budget import document_budget, remaining_seconds
from app.security.documents.policy import validate_document
from app.security.documents.storage import restrict_evidence_projection
from app.security.errors import SecurityRejection
from app.security.privacy import DataClass, classify_field, project_fields
from app.security.privacy_model import (
    model_case_allowed,
    model_privacy_scope,
    prepare_model_input,
)
from app.security.privacy_reports import report_view
from app.services.accounts import (
    authorization_snapshot,
    create_account,
    create_session,
    grant_account_permissions,
)
from app.services.intake_processing import (
    AgenticModelRouter,
    ModelDisclosureDenied,
)
from app.services.intake_store import add_case
from app.services.workspace_store import WORKSPACE_ID, empty_workspace
from security import test_request_security as http_fixture

NOW = "2026-12-01T12:00:00+00:00"
FAKE_SSN = "000-00-4321"
MODEL_ORIGIN = "https://test-model.example.invalid"


class PrivacyPolicyTests(unittest.TestCase):
    def test_unknown_fields_are_confidential_and_restricted_fields_are_normalized(self):
        self.assertEqual(classify_field("Notes from record"), DataClass.CONFIDENTIAL)
        self.assertEqual(classify_field("ＳＳＮ"), DataClass.RESTRICTED)
        self.assertEqual(classify_field("status"), DataClass.INTERNAL)
        self.assertEqual(classify_field("publicFacilityName"), DataClass.PUBLIC)

    def test_nested_masking_preserves_source_and_clinical_text(self):
        text = f"Patient attended. SSN {FAKE_SSN}; DOB: 1900-01-01; synthetic@example.invalid."
        source = {
            "nested": [
                {
                    "ssn": FAKE_SSN,
                    "street_address": "Synthetic Lane",
                    "phone": "000-000-1234",
                    "text": text,
                    "status": None,
                }
            ]
        }
        result = project_fields(source)
        self.assertEqual(source["nested"][0]["text"], text)
        self.assertEqual(result["nested"][0]["status"], None)
        self.assertIn("Patient attended.", result["nested"][0]["text"])
        for value in (
            FAKE_SSN,
            "1900-01-01",
            "synthetic@example.invalid",
            "Synthetic Lane",
            "000-000-1234",
        ):
            self.assertNotIn(value, json.dumps(result))

    def test_request_budget_is_shared_by_nested_inspections(self):
        with patch(
            "app.security.documents.budget.monotonic", side_effect=[100.0, 155.0, 160.0]
        ):
            with document_budget():
                with document_budget():
                    self.assertEqual(remaining_seconds(15), 5)
                with self.assertRaises(SecurityRejection) as raised:
                    remaining_seconds(15)
        self.assertEqual(raised.exception.reason, "document_batch_timeout")
        self.assertEqual(remaining_seconds(15), 15)

    def test_tiff_second_directory_rejected_before_parser(self):
        import struct

        def header(next_ifd):
            return (
                b"II"
                + struct.pack("<HIH", 42, 8, 1)
                + struct.pack("<HHII", 256, 3, 1, 1)
                + struct.pack("<I", next_ifd)
            )

        self.assertEqual(validate_document("single.tiff", header(0)), ".tiff")
        with self.assertRaises(SecurityRejection) as raised:
            validate_document("multi.tiff", header(26) * 2)
        self.assertEqual(raised.exception.reason, "document_image_frames")

    def test_destination_config_rejects_http_paths_wildcards_and_credentials(self):
        for origin in (
            "http://test-model.example.invalid",
            "https://*.example.invalid",
            f"{MODEL_ORIGIN}/v1",
            "https://user@test-model.example.invalid",
        ):
            with self.subTest(origin=origin), self.assertRaises(ValidationError):
                Settings(_env_file=None, privacy_model_origins=[origin])

    def test_model_case_and_original_must_both_be_eligible(self):
        state = {
            "esrsById": {
                "esr-a": {"isSimulated": True},
                "esr-b": {"linkedOriginalEsrId": "esr-a"},
                "esr-c": {"id": "esr-c"},
            }
        }
        self.assertFalse(model_case_allowed(state, "esr-b"))
        self.assertFalse(model_case_allowed(state, "missing"))
        self.assertTrue(model_case_allowed(state, "esr-c"))

    def test_reinspection_removes_derived_evidence_for_affected_case_and_rework(self):
        signed = {"esrId": "case", "values": {"history": "Original clinical statement."}}
        state = {
            "esrsById": {"case": {}, "rework": {"linkedOriginalEsrId": "case"}, "other": {}},
            "evidenceDocumentsById": {
                "document": {"esrId": "case", "security": {"status": "clean"}}
            },
            "triageDossiersByEsrId": {"case": {"caseOverview": "Stale excerpt"}},
            "aiInsightsById": {"case-ai": {"esrId": "case"}},
            "dbqsById": {
                "dbq": {"esrId": "rework", "draftMedicalReview": {"summary": "Stale"}}
            },
            "dbqVersionsById": {"signed": signed},
            "qaReviewsById": {
                "review": {"esrId": "rework", "aiAudit": {"summary": "Stale"}},
                "other": {"esrId": "other", "aiAudit": {"summary": "Authorized other case"}},
            },
        }
        blocked = SecurityRejection(409, "document_scan_rejected", "Document is unavailable.")
        with patch("app.security.documents.storage.verified_original", side_effect=blocked):
            restrict_evidence_projection(Mock(), state)
        self.assertEqual(
            state["evidenceDocumentsById"]["document"]["security"]["status"], "unavailable"
        )
        self.assertEqual(state["triageDossiersByEsrId"], {})
        self.assertEqual(state["aiInsightsById"], {})
        self.assertNotIn("draftMedicalReview", state["dbqsById"]["dbq"])
        self.assertNotIn("aiAudit", state["qaReviewsById"]["review"])
        self.assertIn("aiAudit", state["qaReviewsById"]["other"])
        self.assertEqual(state["dbqVersionsById"]["signed"], signed)

    def test_report_rows_omit_unexpected_nested_values_and_enforce_row_limit(self):
        report = {
            "report": "daily-nightly-status",
            "rows": [
                {"esrId": "case", "status": {"confidential": "unexpected"}},
                {"esrId": "other", "status": "pending", "veteranName": "Synthetic Subject"},
            ],
        }
        self.assertEqual(
            report_view(report)["rows"],
            [
                {"esrId": "case"},
                {"esrId": "other", "status": "pending"},
            ],
        )
        with (
            patch.object(settings, "privacy_report_max_rows", 1),
            self.assertRaises(SecurityRejection),
        ):
            report_view(report)


class ModelPrivacyTests(unittest.TestCase):
    def setUp(self):
        state = {"veteransById": {"synthetic": {"displayName": "Synthetic Exampleperson"}}}
        context = model_privacy_scope("synthetic-actor", state)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        configuration = patch.multiple(
            settings,
            intake_provider="azure-openai",
            privacy_model_origins=[MODEL_ORIGIN],
            azure_openai_endpoint=MODEL_ORIGIN,
            azure_openai_api_key=SecretStr("mock-key"),
            secondary_llm_url=MODEL_ORIGIN + "/v1/chat",
            secondary_llm_model="synthetic-model",
            secondary_llm_api_key=SecretStr("mock-key"),
        )
        configuration.start()
        self.addCleanup(configuration.stop)
        self.router = AgenticModelRouter()
        self.src = [
            {
                "id": "doc-private-reference",
                "label": "file-name-with-person.pdf",
                "excerpt": "Synthetic Exampleperson had normal range of motion. SSN "
                + FAKE_SSN,
                "unexpected": "unrelated-file-contents",
                "email": "someone@example.invalid",
            }
        ]

    @contextmanager
    def disclosure(self, authorized):
        with execution_scope(
            "workspace.review_stage", actor="synthetic-actor", role="staff", esr_id="case",
            organization="synthetic-org", evidence_version="test-version",
            authorized=authorized, permission="triage:prepare",
        ):
            yield

    @staticmethod
    def response(content):
        return Mock(
            status_code=200,
            json=lambda: {
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(content)}}
                ],
            },
        )

    def test_primary_payload_and_valid_reference_round_trip(self):
        def post(url, **request):
            self.assertEqual(url, MODEL_ORIGIN + "/openai/v1/chat/completions")
            payload = request["json"]["messages"][1]["content"]
            for marker in (
                "Synthetic Exampleperson",
                FAKE_SSN,
                "file-name-with-person",
                "unrelated-file-contents",
                "someone@example.invalid",
                "doc-private-reference",
            ):
                self.assertNotIn(marker, payload)
            self.assertIn("normal range of motion", payload)
            entries = json.loads(payload)
            return self.response({"source_ids": [entries[0]["id"]], "text": "Range assessed."})

        with (
            self.disclosure(lambda: True),
            patch("app.services.intake_processing._bounded_post", side_effect=post) as request,
        ):
            output = self.router._call_azure(
                "stage_review", {}, "Fixed instruction", self.src, 100
            )
        request.assert_called_once()
        self.assertEqual(json.loads(output)["source_ids"], ["doc-private-reference"])

    def test_each_purpose_preserves_approved_clinical_text_without_unrelated_data(self):
        payloads = {
            "intake_review_suggestion": {"page": 1, "text": "Clinical evidence"},
            "stage_review": {"id": "doc-case-evidence", "excerpt": "Clinical evidence"},
            "clinical_dbq_extract": {"id": "doc-case-evidence", "excerpt": "Clinical evidence"},
            "clinical_medical_review": {
                "id": "doc-case-evidence",
                "excerpt": "Clinical evidence",
            },
            "triage_case_summary": {
                "contentionId": "esr-private-contention",
                "excerpts": [{"citation": "file.pdf", "excerpt": "Clinical evidence"}],
            },
            "stage5_qa_clinical_audit": {
                "sourceId": "case-context",
                "text": json.dumps(
                    {
                        "lockedValues": {"history": "Clinical evidence", "ssn": FAKE_SSN},
                        "esrSummary": {
                            "examPathway": "standard",
                            "displayName": "Synthetic Exampleperson",
                        },
                        "unrelatedCase": {"history": "DO NOT DISCLOSE"},
                    }
                ),
            },
        }
        for purpose, source in payloads.items():
            with self.subTest(purpose=purpose):
                projected = prepare_model_input(
                    MODEL_ORIGIN,
                    [MODEL_ORIGIN],
                    purpose,
                    [
                        {
                            **source,
                            "entireWorkspace": "DO NOT DISCLOSE",
                        }
                    ],
                )
                payload = json.dumps(projected)
                self.assertIn("Clinical evidence", payload)
                for marker in (
                    FAKE_SSN,
                    "Synthetic Exampleperson",
                    "DO NOT DISCLOSE",
                    "doc-case-evidence",
                    "esr-private-contention",
                    "file.pdf",
                ):
                    self.assertNotIn(marker, payload)

    def test_local_unapproved_and_revoked_requests_never_post(self):
        for values, check in (
            ({"intake_provider": "local"}, lambda: True),
            ({"privacy_model_origins": []}, lambda: True),
            ({}, lambda: False),
        ):
            config = patch.multiple(settings, **values) if values else nullcontext()
            with self.subTest(values=values), config, self.disclosure(check):
                with (
                    patch("app.services.intake_processing._bounded_post") as request,
                    self.assertRaises(ModelDisclosureDenied),
                ):
                    self.router._call_azure(
                        "stage_review", {}, "Fixed instruction", self.src, 100
                    )
                request.assert_not_called()

    def test_secondary_blocks_sensitive_output_and_never_retries_privacy_denial(self):
        with (
            self.disclosure(lambda: True),
            patch(
                "app.services.intake_processing._bounded_post",
                return_value=self.response({"text": "DOB 1900-01-01"}),
            ) as request,
            self.assertLogs(http_fixture.EVENT_LOG, level="WARNING") as log,
        ):
            with self.assertRaises(ModelDisclosureDenied):
                self.router._call_secondary(
                    "stage_review", {}, "Fixed instruction", self.src, 100
                )
        self.assertEqual(request.call_count, 1)
        self.assertIn("privacy_model_output_denied", log.output[0])
        self.assertNotIn("1900-01-01", log.output[0])

    def test_model_result_rejected_after_authority_changes(self):
        with (
            self.disclosure(Mock(side_effect=[True, True, False])),
            patch(
                "app.services.intake_processing._bounded_post",
                return_value=self.response({"text": "Clinical summary"}),
            ) as request,
        ):
            with self.assertRaises(ModelDisclosureDenied):
                self.router._call_azure("stage_review", {}, "Fixed instruction", self.src, 100)
        request.assert_called_once()


class PrivacyRouteTests(unittest.TestCase):
    setUp = http_fixture.SecurityHttpTests.setUp
    new_app = http_fixture.SecurityHttpTests.new_app
    new_client = http_fixture.SecurityHttpTests.new_client
    sign_in = http_fixture.SecurityHttpTests.sign_in
    assign_fixture = http_fixture.SecurityHttpTests.assign_fixture
    csrf_headers = http_fixture.SecurityHttpTests.csrf_headers

    def seed(self):
        state = empty_workspace()
        visible = add_case(state, "Synthetic Visible", ["Knee condition"], self.actor, NOW)
        hidden = add_case(state, "Synthetic Hidden", ["Unrelated record"], self.actor, NOW)
        visible.update(
            esrType="rework", esrCompletionStatus="=SYNTHETIC", newPrivateField=FAKE_SSN
        )
        state["veteransById"][visible["veteranId"]].update(
            phone="000-000-9876",
            email="visible@example.invalid",
            ssn=FAKE_SSN,
            birthDate="1900-01-01",
        )
        with Session(self.engine) as db:
            self.assign_fixture(db, self.actor, visible["id"])
            db.add(WorkspaceSnapshot(id=WORKSPACE_ID, state=state, revision=0))
            db.commit()
        self.sign_in()
        return visible, hidden

    def add_permissions(self, *items):
        admin = create_account(
            "privacy-admin@example.invalid", http_fixture.PASSWORD, role="admin"
        )
        _, granted = authorization_snapshot(self.actor)
        grant_account_permissions(
            create_session(admin, None), self.actor, set(granted) | set(items)
        )
        self.client.cookies.clear()
        response = self.client.post(
            "/api/auth/login",
            json={"email": http_fixture.EMAIL, "password": http_fixture.PASSWORD},
            headers={**self.csrf_headers(), "Origin": http_fixture.LOCAL},
        )
        self.assertEqual(response.status_code, 200, response.text)

    def test_scope_and_restricted_fields_are_applied_in_workspace_and_cases(self):
        visible, hidden = self.seed()
        for url in ("/api/workspace", "/api/cases", f"/api/cases/{visible['id']}"):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertNotIn(FAKE_SSN, response.text)
            self.assertNotIn("visible@example.invalid", response.text)
            self.assertNotIn("Synthetic Hidden", response.text)
            self.assertNotIn("newPrivateField", response.text)
        self.assertEqual(self.client.get(f"/api/cases/{hidden['id']}").status_code, 404)
        self.add_permissions("appointment:read", "appointment:manage")
        result = self.client.get("/api/workspace").json()
        contact = result["veteransById"][visible["veteranId"]]
        self.assertEqual(contact["phone"], "000-000-9876")
        self.assertEqual(contact["email"], "visible@example.invalid")
        self.assertNotIn("birthDate", contact)

    def test_operational_export_requires_grant_and_cannot_exceed_case_scope(self):
        visible, hidden = self.seed()
        url = "/api/reports/daily-nightly-status?date=2026-12-01"
        default = self.client.get(url)
        self.assertEqual(default.status_code, 200, default.text)
        self.assertEqual([row["esrId"] for row in default.json()["rows"]], [visible["id"]])
        self.assertEqual(self.client.get(url + "&format=csv").status_code, 403)
        self.add_permissions("privacy:export")
        csv_response = self.client.get(url + "&format=csv")
        self.assertEqual(csv_response.status_code, 200, csv_response.text)
        rows = list(csv.DictReader(io.StringIO(csv_response.text)))
        self.assertEqual(rows[0]["status"], "'=SYNTHETIC")
        self.assertNotIn(hidden["id"], csv_response.text)
        self.assertNotIn("Synthetic Visible", csv_response.text)

    def test_ecr_uses_case_relationship_and_redacts_returned_notes(self):
        visible, hidden = self.seed()
        self.add_permissions("delivery:reconcile")
        endpoint = "/api/reports/ecr-reconsiderations"
        headers = {**self.csrf_headers(), "Origin": http_fixture.LOCAL}
        body = {
            "ecrReference": "ECR-SYNTHETIC",
            "receivedAt": "2026-12-01",
            "note": f"SSN {FAKE_SSN}",
        }
        self.assertEqual(
            self.client.post(
                endpoint, json={**body, "reworkEsrId": hidden["id"]}, headers=headers
            ).status_code,
            404,
        )
        created = self.client.post(
            endpoint, json={**body, "reworkEsrId": visible["id"]}, headers=headers
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.assertNotIn(FAKE_SSN, created.text)
        self.assertEqual(
            self.client.get(endpoint, params={"case_id": hidden["id"]}).status_code, 404
        )
        listing = self.client.get(endpoint, params={"case_id": visible["id"]})
        self.assertEqual(len(listing.json()["records"]), 1)
        self.assertNotIn(FAKE_SSN, listing.text)
