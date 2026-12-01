"""Authoritative backend Stage 6 Delivery, Contention RAP, DB Idempotency & Rework ESR tests."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.database import Base
from app.models import AuditEvent, Stage6DeliveryOperation
from app.services.delivery_rules import (
    enforce_delivery_gates,
    evaluate_esr_closure_safety_and_terminal_state,
    evaluate_pdf_and_diagnostic_readiness,
    evaluate_revision_integrity,
    run_deterministic_delivery_rules,
    sanitize_and_quarantine_raw_psych_materials,
)
from app.services.qa_rules import enforce_backend_stage6_delivery, run_deterministic_qa_rules


def _sample_stage6_state() -> dict:
    return {
        "revision": 1,
        "veteransById": {"vet-1": {"id": "vet-1", "displayName": "Jordan Sample"}},
        "esrsById": {
            "esr-1": {
                "id": "esr-1",
                "veteranId": "vet-1",
                "aepRecordedAt": "2026-03-01T00:00:00Z",
                "contentionIds": ["cont-1", "cont-2"],
                "evidenceDocumentIds": ["doc-1"],
            }
        },
        "contentionsById": {
            "cont-1": {
                "id": "cont-1",
                "esrId": "esr-1",
                "title": "Knee condition",
                "evidenceDocumentIds": ["doc-1"],
                "examinationRequirementIds": ["req-1"],
            },
            "cont-2": {
                "id": "cont-2",
                "esrId": "esr-1",
                "title": "Hearing loss",
                "evidenceDocumentIds": ["doc-1"],
                "examinationRequirementIds": ["req-2"],
            },
        },
        "evidenceDocumentsById": {
            "doc-1": {
                "id": "doc-1",
                "esrId": "esr-1",
                "title": "VA Record",
                "classificationStatus": "indexed",
                "classifiedPageCount": 2,
                "unreadablePageCount": 0,
                "extractedText": "Right knee MRI meniscus tear.",
            }
        },
        "examinationRequirementsById": {
            "req-1": {"id": "req-1", "esrId": "esr-1", "status": "completed", "dbqIds": ["dbq-1"]},
            "req-2": {"id": "req-2", "esrId": "esr-1", "status": "approved", "dbqIds": []},
        },
        "examinationsById": {
            "exam-1": {"id": "exam-1", "esrId": "esr-1", "examinerId": "ex-1", "requirementIds": ["req-1"], "appointmentIds": ["appt-1"], "diagnosticOrderIds": []}
        },
        "appointmentsById": {"appt-1": {"id": "appt-1", "esrId": "esr-1", "examinerId": "ex-1", "status": "completed", "startsAt": "2026-03-02T10:00:00Z"}},
        "examinersById": {
            "ex-1": {
                "id": "ex-1",
                "displayName": "Dr. Lee",
                "credentials": ["MD"],
                "licenses": [{"state": "OH", "status": "active", "expiresAt": "2028-01-01"}],
                "training": [{"course": "VA C&P", "status": "current", "expiresAt": "2028-01-01"}],
            }
        },
        "dbqsById": {
            "dbq-1": {
                "id": "dbq-1",
                "esrId": "esr-1",
                "examinationId": "exam-1",
                "contentionIds": ["cont-1"],
                "formType": "Knee and Lower Leg Conditions DBQ",
                "formVersion": "synthetic-v2",
                "status": "approved-for-package",
                "currentVersionId": "ver-1",
                "signedVersionId": "ver-1",
                "localReviewState": "review-recorded",
                "localAttestation": {"versionId": "ver-1", "staffActorId": "clin-1", "examinerId": "ex-1", "examinerName": "Dr. Lee", "credentials": ["MD"]},
            }
        },
        "dbqVersionsById": {
            "ver-1": {
                "id": "ver-1",
                "dbqId": "dbq-1",
                "versionNumber": 1,
                "formVersion": "synthetic-v2",
                "values": {"history": "Knee injury.", "findings": "ROM 0-120 deg.", "rationale": "Consistent with strain.", "recordsReviewed": "doc-1"},
            }
        },
        "qaReviewsById": {
            "qa-1": {
                "id": "qa-1",
                "esrId": "esr-1",
                "dbqId": "dbq-1",
                "versionId": "ver-1",
                "status": "approved",
                "findingIds": [],
            }
        },
        "qaFindingsById": {},
        "resultsPackagesById": {
            "pkg-1": {
                "id": "pkg-1",
                "esrId": "esr-1",
                "preparationStatus": "ready-for-review",
                "contentionDeliveries": {
                    "cont-1": {"contentionId": "cont-1", "revisionIds": {"dbq-1": "ver-1"}, "documentUploadStatus": "uploaded"}
                },
            }
        },
    }


class Stage6DeliveryBackendTests(unittest.TestCase):
    def _mem_session(self):
        eng = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(eng)
        return sessionmaker(bind=eng, autoflush=False, autocommit=False)

    def test_stage6_rbac_and_digest_staleness_guard(self) -> None:
        state = _sample_stage6_state()
        run_deterministic_qa_rules(None, state, "qa-1")
        state["qaReviewsById"]["qa-1"]["status"] = "approved"
        state["qaReviewsById"]["qa-1"]["approvedEvidenceDigest"] = state["qaReviewsById"]["qa-1"]["evidenceDigest"]

        # Clinician / QA roles cannot perform delivery commands
        with self.assertRaises(HTTPException) as err_role:
            enforce_backend_stage6_delivery(None, state, "sendContentionRap", ["pkg-1", ["cont-1"]], "user-1", "clinician")
        self.assertEqual(err_role.exception.status_code, 403)

        # Clean delivery succeeds even if requirement status/version incremented during QA approval
        state["examinationRequirementsById"]["req-1"]["version"] = 2
        Session = self._mem_session()
        with Session() as db:
            meta = enforce_backend_stage6_delivery(db, state, "sendContentionRap", ["pkg-1", ["cont-1"]], "user-del", "staff")
            self.assertEqual(meta["dbOpKind"], "rap-send")

            # Mutate evidence doc prior to delivery -> must reject with 422 and mark QA stale
            state["evidenceDocumentsById"]["doc-1"]["extractedText"] = "NEW CONTRADICTORY IMAGING FINDING"
            with self.assertRaises(HTTPException) as err_stale:
                enforce_backend_stage6_delivery(db, state, "sendContentionRap", ["pkg-1", ["cont-1"]], "user-del", "staff")
            self.assertEqual(err_stale.exception.status_code, 422)
            self.assertTrue(state["qaReviewsById"]["qa-1"]["isStale"])

    def test_db_idempotency_blocks_duplicate_rap_and_duplicate_rework_esr(self) -> None:
        state = _sample_stage6_state()
        run_deterministic_qa_rules(None, state, "qa-1")
        state["qaReviewsById"]["qa-1"]["status"] = "approved"
        state["qaReviewsById"]["qa-1"]["approvedEvidenceDigest"] = state["qaReviewsById"]["qa-1"]["evidenceDigest"]
        Session = self._mem_session()
        with Session() as db:
            # First RAP send registers idempotency key
            meta = enforce_backend_stage6_delivery(db, state, "sendContentionRap", ["pkg-1", ["cont-1"]], "user-del", "staff")
            db.add(Stage6DeliveryOperation(esr_id="esr-1", operation_kind=meta["dbOpKind"], idempotency_key=meta["dbOpKey"], status="completed", result_summary={}))
            db.commit()

            # Duplicate RAP send with same revision lock raises 409
            with self.assertRaises(HTTPException) as dup_rap:
                enforce_backend_stage6_delivery(db, state, "sendContentionRap", ["pkg-1", ["cont-1"]], "user-del", "staff")
            self.assertEqual(dup_rap.exception.status_code, 409)

            # Duplicate incoming Rework ESR also blocked with 409
            rw_arg = [{"originalEsrId": "esr-1", "affectedContentionIds": ["cont-1", "cont-2"], "reworkCategory": "insufficient", "vaSpecialInstructions": "Add ROM degrees."}]
            rw_meta = enforce_backend_stage6_delivery(db, state, "createLinkedReworkESR", rw_arg, "user-del", "staff")
            db.add(Stage6DeliveryOperation(esr_id="esr-1", operation_kind=rw_meta["dbOpKind"], idempotency_key=rw_meta["dbOpKey"], status="completed", result_summary={}))
            db.commit()

            with self.assertRaises(HTTPException) as dup_rw:
                enforce_backend_stage6_delivery(db, state, "createLinkedReworkESR", rw_arg, "user-del", "staff")
            self.assertEqual(dup_rw.exception.status_code, 409)

            # Rework Assessment routing validation and idempotency
            rw_decision_qa = {"route": "report-correction", "assessmentNote": "Route to Stage 5 QA first with pinned defect note."}
            assess_meta = enforce_backend_stage6_delivery(db, state, "assessReworkESR", ["rw-esr-1", rw_decision_qa], "user-del", "staff")
            self.assertEqual(assess_meta["dbOpKind"], "rework-assess")
            db.add(Stage6DeliveryOperation(esr_id="rw-esr-1", operation_kind=assess_meta["dbOpKind"], idempotency_key=assess_meta["dbOpKey"], status="completed", result_summary={}))
            db.commit()

            # Duplicate rework assessment blocked with 409
            with self.assertRaises(HTTPException) as dup_assess:
                enforce_backend_stage6_delivery(db, state, "assessReworkESR", ["rw-esr-1", rw_decision_qa], "user-del", "staff")
            self.assertEqual(dup_assess.exception.status_code, 409)

            # Additional examination route accepted
            rw_decision_sched = {"route": "additional-exam", "assessmentNote": "Reopen Stage 3 Scheduling for affected contention."}
            sched_meta = enforce_backend_stage6_delivery(db, state, "assessReworkESR", ["rw-esr-1", rw_decision_sched], "user-del", "staff")
            self.assertEqual(sched_meta["dbOpKind"], "rework-assess")

            # Invalid route rejected with 422
            with self.assertRaises(HTTPException) as invalid_route:
                enforce_backend_stage6_delivery(db, state, "assessReworkESR", ["rw-esr-1", {"route": "invalid-dead-end", "assessmentNote": "test"}], "user-del", "staff")
            self.assertEqual(invalid_route.exception.status_code, 422)

            # Unauthorized role rejected with 403
            with self.assertRaises(HTTPException) as err_role:
                enforce_backend_stage6_delivery(db, state, "assessReworkESR", ["rw-esr-1", rw_decision_qa], "user-clin", "clinician")
            self.assertEqual(err_role.exception.status_code, 403)

    def test_delivery_gate1_revision_integrity_match(self) -> None:
        """Gate 1: Clinician attestation, Stage 5 QA approval, and RAP manifest revisions must match exactly."""
        state = _sample_stage6_state()
        run_deterministic_qa_rules(None, state, "qa-1")
        state["qaReviewsById"]["qa-1"]["status"] = "approved"

        # Baseline: clean state matches exactly (ver-1 across all three)
        res = evaluate_revision_integrity(state, "pkg-1", ["cont-1"])
        self.assertTrue(res["passed"])

        # Mismatch 1: Clinician signed ver-1, but DBQ current is mutated to ver-2
        state_mismatch_clin = _sample_stage6_state()
        state_mismatch_clin["qaReviewsById"]["qa-1"]["status"] = "approved"
        state_mismatch_clin["dbqsById"]["dbq-1"]["currentVersionId"] = "ver-2"
        res_clin = evaluate_revision_integrity(state_mismatch_clin, "pkg-1", ["cont-1"])
        self.assertFalse(res_clin["passed"])
        self.assertTrue(any("clinician attestation revision" in m for m in res_clin["mismatches"]))

        # Mismatch 2: QA approved an older version ver-1, but clinician signed ver-2
        state_mismatch_qa = _sample_stage6_state()
        state_mismatch_qa["dbqsById"]["dbq-1"]["currentVersionId"] = "ver-2"
        state_mismatch_qa["dbqsById"]["dbq-1"]["localAttestation"]["versionId"] = "ver-2"
        state_mismatch_qa["qaReviewsById"]["qa-1"]["status"] = "approved"
        state_mismatch_qa["qaReviewsById"]["qa-1"]["versionId"] = "ver-1"
        res_qa = evaluate_revision_integrity(state_mismatch_qa, "pkg-1", ["cont-1"])
        self.assertFalse(res_qa["passed"])
        self.assertTrue(any("Stage 5 QA-approved revision" in m for m in res_qa["mismatches"]))

        # Mismatch 3: RAP manifest references ver-1, but current is ver-2
        state_mismatch_manifest = _sample_stage6_state()
        state_mismatch_manifest["dbqsById"]["dbq-1"]["currentVersionId"] = "ver-2"
        state_mismatch_manifest["dbqsById"]["dbq-1"]["localAttestation"]["versionId"] = "ver-2"
        state_mismatch_manifest["qaReviewsById"]["qa-1"]["status"] = "approved"
        state_mismatch_manifest["qaReviewsById"]["qa-1"]["versionId"] = "ver-2"
        state_mismatch_manifest["resultsPackagesById"]["pkg-1"]["contentionDeliveries"]["cont-1"]["revisionIds"]["dbq-1"] = "ver-1"
        res_manifest = evaluate_revision_integrity(state_mismatch_manifest, "pkg-1", ["cont-1"])
        self.assertFalse(res_manifest["passed"])
        self.assertTrue(any("RAP manifest revision" in m for m in res_manifest["mismatches"]))

    def test_delivery_gate2_privacy_strip_raw_psych_materials(self) -> None:
        """Gate 2: Strip raw psychological protocols from VA manifest and flag for 3-year local retention."""
        state = _sample_stage6_state()
        state["evidenceDocumentsById"]["doc-raw-psych"] = {
            "id": "doc-raw-psych",
            "esrId": "esr-1",
            "title": "WAIS-IV Raw Protocol & Subtest Score Sheet",
            "category": "raw-psych-testing",
            "classificationStatus": "indexed",
        }
        state["resultsPackagesById"]["pkg-1"]["evidenceDocumentIds"] = ["doc-1", "doc-raw-psych"]
        state["resultsPackagesById"]["pkg-1"]["preparedManifest"] = {"evidenceDocumentIds": ["doc-1", "doc-raw-psych"]}

        # Run Gate 2
        res = sanitize_and_quarantine_raw_psych_materials(state, "pkg-1")
        self.assertTrue(res["passed"])
        self.assertEqual(res["quarantinedCount"], 1)

        # Raw document quarantined for 3 years and stripped
        raw_doc = state["evidenceDocumentsById"]["doc-raw-psych"]
        self.assertEqual(raw_doc["quarantineStatus"], "quarantined-local-3yr")
        self.assertEqual(raw_doc["retentionYears"], 3)
        self.assertTrue(raw_doc["strippedFromVaDelivery"])
        self.assertNotIn("doc-raw-psych", state["resultsPackagesById"]["pkg-1"]["evidenceDocumentIds"])
        self.assertNotIn("doc-raw-psych", state["resultsPackagesById"]["pkg-1"]["preparedManifest"]["evidenceDocumentIds"])
        # Clinical summary evidence doc remains
        self.assertIn("doc-1", state["resultsPackagesById"]["pkg-1"]["evidenceDocumentIds"])

    def test_delivery_gate3_pdf_security_and_diagnostic_review(self) -> None:
        """Gate 3: Verify DBQ PDFs are unlocked and all ordered diagnostic results are reviewed."""
        state = _sample_stage6_state()

        # Baseline: clean state with no orders -> passes
        res_clean = evaluate_pdf_and_diagnostic_readiness(state, "pkg-1", ["cont-1"])
        self.assertTrue(res_clean["passed"])

        # Failure 1: DBQ PDF is password-protected or encrypted
        state_locked = _sample_stage6_state()
        state_locked["dbqsById"]["dbq-1"]["pdfSecurityLocked"] = True
        res_locked = evaluate_pdf_and_diagnostic_readiness(state_locked, "pkg-1", ["cont-1"])
        self.assertFalse(res_locked["passed"])
        self.assertTrue(any("password-protected or encrypted" in b for b in res_locked["blockers"]))

        # Failure 2: Contention has an unreviewed diagnostic test result
        state_diag = _sample_stage6_state()
        state_diag["diagnosticOrdersById"] = {
            "order-1": {"id": "order-1", "esrId": "esr-1", "contentionId": "cont-1", "testName": "Knee X-Ray", "resultId": "res-1"}
        }
        state_diag["diagnosticResultsById"] = {
            "res-1": {"id": "res-1", "orderId": "order-1", "status": "unreviewed", "reviewedAt": None}
        }
        res_diag = evaluate_pdf_and_diagnostic_readiness(state_diag, "pkg-1", ["cont-1"])
        self.assertFalse(res_diag["passed"])
        self.assertTrue(any("has not been reviewed" in b for b in res_diag["blockers"]))

        # Resolution: Mark result reviewed -> passes
        state_diag["diagnosticResultsById"]["res-1"]["status"] = "reviewed"
        state_diag["diagnosticResultsById"]["res-1"]["reviewedAt"] = "2026-03-02T12:00:00Z"
        res_diag_ok = evaluate_pdf_and_diagnostic_readiness(state_diag, "pkg-1", ["cont-1"])
        self.assertTrue(res_diag_ok["passed"])

    def test_delivery_gate4_terminal_closure_and_24h_safety_reporting(self) -> None:
        """Gate 4: Block ESR closure if any contention is non-terminal or any safety incident lacks 24h report."""
        state = _sample_stage6_state()

        # Failure 1: Contentions are not terminal
        state["contentionsById"]["cont-1"]["status"] = "approved-for-exam"
        state["contentionsById"]["cont-1"]["simulatedDisposition"] = None
        state["contentionsById"]["cont-2"]["status"] = "approved-for-exam"
        state["contentionsById"]["cont-2"]["simulatedDisposition"] = None
        res_non_terminal = evaluate_esr_closure_safety_and_terminal_state(state, "esr-1")
        self.assertFalse(res_non_terminal["passed"])
        self.assertTrue(any("is in non-terminal state" in b for b in res_non_terminal["blockers"]))

        # Mark both contentions terminal (cont-1 accepted, cont-2 cancelled)
        state["contentionsById"]["cont-1"]["status"] = "delivered"
        state["contentionsById"]["cont-1"]["simulatedDisposition"] = "accepted"
        state["contentionsById"]["cont-2"]["status"] = "cancelled"
        state["contentionsById"]["cont-2"]["simulatedDisposition"] = "cancelled"

        # Failure 2: Critical diagnostic finding without logged 24-hour incident report
        state["diagnosticResultsById"] = {
            "res-crit": {"id": "res-crit", "esrId": "esr-1", "sourceReference": "STAT Chem Panel", "isCritical": True, "incidentReportLogged": False}
        }
        res_unreported = evaluate_esr_closure_safety_and_terminal_state(state, "esr-1")
        self.assertFalse(res_unreported["passed"])
        self.assertTrue(any("lacks a logged 24-hour" in b for b in res_unreported["blockers"]))

        # Resolution: Log 24h incident report
        state["diagnosticResultsById"]["res-crit"]["incidentReportLogged"] = True
        state["diagnosticResultsById"]["res-crit"]["incidentReportAt"] = "2026-03-02T11:00:00Z"
        res_ok = evaluate_esr_closure_safety_and_terminal_state(state, "esr-1")
        self.assertTrue(res_ok["passed"])

        # End-to-end enforcement via enforce_backend_stage6_delivery for closeESR
        enforce_backend_stage6_delivery(None, state, "closeESR", ["esr-1", "Official reconciliation complete."], "user-del", "staff")

        # Contention-level RAP flow: status remains 'approved-for-exam' while simulatedDisposition is 'rap-delivered'
        state["contentionsById"]["cont-1"]["status"] = "approved-for-exam"
        state["contentionsById"]["cont-1"]["simulatedDisposition"] = "rap-delivered"
        state["resultsPackagesById"]["pkg-1"]["contentionDeliveries"] = {
            "cont-1": {"rapTransmissionStatus": "sent", "receiptConfirmationStatus": "confirmed"}
        }
        res_rap_delivered = evaluate_esr_closure_safety_and_terminal_state(state, "esr-1")
        self.assertTrue(res_rap_delivered["passed"])


class Stage6ReportingTests(unittest.TestCase):
    def test_reporting_subtracts_hold_and_groups_international(self):
        from app.services.reporting import turnaround_record
        state={"veteransById":{"v":{"serviceGroup":"Group 6"}},"activitiesById":{
            "a":{"esrId":"e","entityId":"c","action":"triage-contention-clarified","at":"2026-01-02T00:00:00Z"},
            "b":{"esrId":"e","entityId":"c","action":"triage-clarification-answered","at":"2026-01-04T00:00:00Z"}}}
        row=turnaround_record(state,{"id":"e","veteranId":"v","aepRecordedAt":"2026-01-01T00:00:00Z","dueAt":"2026-01-02T00:00:00Z","workflowClosedAt":"2026-01-06T00:00:00Z"})
        self.assertEqual(row["serviceGroupClass"],"international")
        self.assertEqual(row["clarificationHoldDays"],2)
        self.assertEqual(row["netElapsedCalendarDays"],3)
        self.assertNotIn("adc",row)

    def test_contract_adc_adp_population_targets_and_exclusions(self):
        from app.services.reporting import turnaround_summary
        rows=[
            {"serviceGroupClass":"domestic","status":"completed","netElapsedCalendarDays":10,"slaExcluded":False},
            {"serviceGroupClass":"domestic","status":"completed","netElapsedCalendarDays":80,"slaExcluded":True},
            {"serviceGroupClass":"domestic","status":"pending","netElapsedCalendarDays":12,"slaExcluded":False},
            {"serviceGroupClass":"domestic","status":"cancelled","netElapsedCalendarDays":90,"slaExcluded":False},
            {"serviceGroupClass":"international","status":"completed","netElapsedCalendarDays":35,"slaExcluded":False},
            {"serviceGroupClass":"international","status":"pending","netElapsedCalendarDays":41,"slaExcluded":False},
        ]
        result=turnaround_summary(rows)
        self.assertEqual(result["domestic"]["adc"],10)
        self.assertEqual(result["domestic"]["completedCount"],1)
        self.assertEqual(result["domestic"]["adcTargetDays"],30)
        self.assertEqual(result["domestic"]["adp"],12)
        self.assertEqual(result["domestic"]["pendingCount"],1)
        self.assertEqual(result["domestic"]["adpTargetDays"],26)
        self.assertEqual(result["domestic"]["excludedFromDomesticSlaCount"],1)
        self.assertEqual(result["international"]["adc"],35)
        self.assertTrue(result["international"]["adcTargetMet"])
        self.assertEqual(result["international"]["adp"],41)
        self.assertFalse(result["international"]["adpTargetMet"])

    def test_contract_clock_stops_at_final_rap_receipt_not_package_send(self):
        from datetime import datetime,timezone
        from app.services.reporting import turnaround_record
        state={
            "veteransById":{"v1":{"serviceGroup":"Group 1"}},
            "contentionsById":{"c1":{"id":"c1","esrId":"e1","simulatedDisposition":"rap-delivered"}},
            "resultsPackagesById":{"p1":{"esrId":"e1","contentionDeliveries":{"c1":{
                "rapTransmissionStatus":"sent","receiptConfirmationStatus":"confirmed",
                "rapSentAt":"2026-05-04T00:00:00Z","receiptConfirmedAt":"2026-05-05T00:00:00Z"}}}},
        }
        esr={"id":"e1","veteranId":"v1","contentionIds":["c1"],"esrCompletionStatus":"completed","aepReceivedAtDas":"2026-05-01T00:00:00Z"}
        row=turnaround_record(state,esr,datetime(2026,5,20,tzinfo=timezone.utc))
        self.assertEqual(row["clockStartSource"],"va-das")
        self.assertEqual(row["terminalAt"],"2026-05-05T00:00:00+00:00")
        self.assertEqual(row["netElapsedCalendarDays"],4)

    def test_ecr_challenge_window_is_seven_calendar_days(self):
        from datetime import date
        from app.services.reporting import ecr_challenge_window
        deadline,status=ecr_challenge_window("2026-02-01","2026-02-08",date(2026,2,8))
        self.assertEqual(deadline,date(2026,2,8));self.assertEqual(status,"submitted-on-time")
        with self.assertRaises(ValueError):ecr_challenge_window("2026-02-01","2026-02-09",date(2026,2,9))
        with self.assertRaises(ValueError):ecr_challenge_window("2026-02-01","2026-01-31",date(2026,2,1))

    def test_daily_report_counts_cancellations(self):
        from datetime import date
        from app.services.reporting import daily_status_report
        report=daily_status_report({"esrsById":{"e":{"id":"e","receivedAt":"2026-05-03T00:00:00Z","workflowDisposition":"cancelled"}}},date(2026,5,3))
        self.assertEqual(report["cancelled"],1)


if __name__ == "__main__":
    unittest.main()
