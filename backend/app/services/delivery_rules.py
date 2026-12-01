"""Stage 6 Delivery Deterministic Contract Rules, Privacy Strip, PDF Verification & Closure Safety Gates.

Aligned with VA MDE-NG Solicitation 36C10X27R0001 PWS Sections 5.1, 5.8, 7.2, and P.L. 116-315.
Enforces 4 authoritative Pass/Fail gates:
1. Exact revision match between clinician attestation, Stage 5 QA approval, and the RAP manifest.
2. Strip raw psychological / neuropsychological test protocols from VA upload manifest and flag for 3-year local retention.
3. Verify DBQ PDFs are unlocked and all ordered diagnostic results are reviewed.
4. Block ESR closure if any urgent clinical/safety incident lacks a logged 24-hour incident report, or if any contention is not in a terminal state.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Stage6DeliveryOperation

DELIVERY_RULES_VERSION = "MDE-NG-DELIVERY-36C10X27R0001-2026.1"

# 4 Ordered Deterministic Delivery Rule Keys
ALL_DELIVERY_RULE_KEYS: tuple[str, ...] = (
    "revision-integrity-match",
    "privacy-strip-raw-psych",
    "pdf-security-diagnostic-review",
    "terminal-closure-safety-24h",
)

DELIVERY_RULE_METADATA: dict[str, dict[str, str]] = {
    "revision-integrity-match": {
        "ruleId": "VA-DEL-01",
        "label": "Exact revision match (Attestation, QA approval, RAP manifest)",
        "contractReference": "PWS 5.8 / 7.2 Results Delivery Revision Lock",
        "description": "Verifies that the signed clinician version, QA-approved version, and RAP manifest version match exactly without drift.",
    },
    "privacy-strip-raw-psych": {
        "ruleId": "VA-DEL-02",
        "label": "Quarantine raw psychological test protocols (3-year local retention)",
        "contractReference": "PWS 5.1.1.4 / Privacy Guard for Neuropsych/Psych Testing Materials",
        "description": "Strips raw psychological/neuropsychological test protocols from the VA upload manifest, keeping only clinical summaries for VA delivery.",
    },
    "pdf-security-diagnostic-review": {
        "ruleId": "VA-DEL-03",
        "label": "Unlocked DBQ PDF files & diagnostic results reviewed",
        "contractReference": "PWS 5.1.1.4 / 5.8 Technical PDF Standard & Diagnostic Verification",
        "description": "Ensures DBQ PDFs are unencrypted and accessible, and that all ordered diagnostic testing results have documented clinician review.",
    },
    "terminal-closure-safety-24h": {
        "ruleId": "VA-DEL-04",
        "label": "Terminal contention state & 24h urgent safety incident reporting before ESR closure",
        "contractReference": "PWS 5.1.1.4 / 7.2 ESR Reconciliation, Clinical Safety & Final Close",
        "description": "Blocks ESR closure unless all contentions are confirmed delivered or cancelled, and all urgent clinical/safety incidents have logged 24h incident reports.",
    },
}

RAW_PSYCH_PATTERN = re.compile(
    r"\b(raw[\s_-]*(?:psych|neuropsych|test|protocol|data|score)|wais|wms|mmpi|moca[\s_-]*protocol|raw[\s_-]*protocol)\b",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Gate 1: Exact Revision Match
# ---------------------------------------------------------------------------

def evaluate_revision_integrity(
    state: dict,
    package_id: str,
    selected_contention_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Gate 1: Exact revision match between clinician attestation, Stage 5 QA approval, and RAP manifest."""
    packages = state.get("resultsPackagesById") or {}
    dbqs = state.get("dbqsById") or {}
    qa_reviews = state.get("qaReviewsById") or {}
    contentions = state.get("contentionsById") or {}
    esrs = state.get("esrsById") or {}

    pack = packages.get(package_id) or {}
    esr_id = str(pack.get("esrId") or "")
    esr = esrs.get(esr_id) or {}

    is_tech_rework = esr.get("esrType") == "rework" and (esr.get("reworkDetails") or {}).get("reworkRoute") == "technical-delivery-issue"
    check_esr_id = str((esr.get("reworkDetails") or {}).get("originalEsrId") or esr_id) if is_tech_rework else esr_id

    target_cids = selected_contention_ids if selected_contention_ids is not None else list(pack.get("contentionDeliveries", {}).keys()) or list(esr.get("contentionIds") or [])

    mismatches: list[str] = []
    verified_dbqs: list[str] = []

    for cid in target_cids:
        cont = contentions.get(cid)
        if not cont or cont.get("simulatedDisposition") == "cancelled":
            continue

        linked_dbqs = [
            d for d in dbqs.values()
            if d.get("esrId") == check_esr_id and (is_tech_rework or cid in (d.get("contentionIds") or []))
        ]

        if not linked_dbqs:
            mismatches.append(f"Contention '{cid}' has no linked DBQ reports.")
            continue

        for dbq in linked_dbqs:
            dbq_id = str(dbq.get("id"))
            current_ver = str(dbq.get("currentVersionId") or "")

            # 1. Clinician sign-off / attestation version
            attestation = dbq.get("localAttestation") or {}
            attestation_ver = str(attestation.get("versionId") or dbq.get("signedVersionId") or "")
            if not attestation_ver:
                mismatches.append(f"DBQ '{dbq_id}' has no clinician signature or attestation.")
            elif attestation_ver != current_ver:
                mismatches.append(
                    f"DBQ '{dbq_id}' clinician attestation revision '{attestation_ver}' does not match current revision '{current_ver}'."
                )

            # 2. Stage 5 QA approval version
            qa_review = next(
                (
                    r for r in qa_reviews.values()
                    if r.get("dbqId") == dbq_id and r.get("status") == "approved"
                ),
                None,
            )
            if not qa_review:
                mismatches.append(f"DBQ '{dbq_id}' has no approved Stage 5 QA review.")
            elif qa_review.get("isStale"):
                mismatches.append(f"DBQ '{dbq_id}' Stage 5 QA review is stale; QA re-approval required.")
            else:
                qa_ver = str(qa_review.get("versionId") or "")
                if qa_ver != current_ver:
                    mismatches.append(
                        f"DBQ '{dbq_id}' Stage 5 QA-approved revision '{qa_ver}' does not match current revision '{current_ver}'."
                    )

            # 3. RAP manifest revision
            contention_deliveries = pack.get("contentionDeliveries") or {}
            c_delivery = contention_deliveries.get(cid) or {}
            rev_map = c_delivery.get("revisionIds") or {}
            if dbq_id in rev_map:
                manifest_ver = str(rev_map[dbq_id])
                if manifest_ver != current_ver:
                    mismatches.append(
                        f"DBQ '{dbq_id}' RAP manifest revision '{manifest_ver}' does not match current revision '{current_ver}'."
                    )

            verified_dbqs.append(dbq_id)

    passed = len(mismatches) == 0
    detail = "Exact revision match verified across clinician attestation, QA approval, and RAP manifest." if passed else " ; ".join(mismatches)

    return {
        "key": "revision-integrity-match",
        "ruleId": DELIVERY_RULE_METADATA["revision-integrity-match"]["ruleId"],
        "label": DELIVERY_RULE_METADATA["revision-integrity-match"]["label"],
        "status": "passed" if passed else "failed",
        "passed": passed,
        "detail": detail,
        "mismatches": mismatches,
        "verifiedDbqIds": list(set(verified_dbqs)),
    }


# ---------------------------------------------------------------------------
# Gate 2: Privacy Strip & Quarantine Raw Psychological Test Protocols
# ---------------------------------------------------------------------------

def sanitize_and_quarantine_raw_psych_materials(
    state: dict,
    package_id: str,
) -> dict[str, Any]:
    """Gate 2: Strip raw psychological/neuropsychological test protocols from VA upload manifest and flag for 3-year local retention."""
    packages = state.get("resultsPackagesById") or {}
    evidence_docs = state.get("evidenceDocumentsById") or {}
    pack = packages.get(package_id) or {}
    esr_id = str(pack.get("esrId") or "")

    quarantined_ids: list[str] = []
    stripped_titles: list[str] = []
    now = _now_iso()
    retention_year = datetime.now(UTC).year + 3

    # Scan all evidence documents for raw psychological testing materials
    for doc_id, doc in evidence_docs.items():
        if not esr_id or doc.get("esrId") != esr_id:
            continue

        title = str(doc.get("title") or "")
        cat = str(doc.get("category") or "")
        is_raw = bool(
            doc.get("isRawPsychologicalMaterial")
            or cat in {"raw-psych-testing", "psych-test-protocol", "neuropsych-protocol", "raw-test-protocol"}
            or doc.get("quarantineStatus") in {"quarantined", "quarantined-local-3yr"}
            or RAW_PSYCH_PATTERN.search(title)
        )

        if is_raw:
            # Quarantine and flag for 3-year local retention
            doc["isRawPsychologicalMaterial"] = True
            doc["quarantineStatus"] = "quarantined-local-3yr"
            doc["retentionYears"] = 3
            doc["localRetentionUntil"] = f"{retention_year}-12-31T23:59:59Z"
            doc["strippedFromVaDelivery"] = True
            doc["quarantinedAt"] = doc.get("quarantinedAt") or now
            doc["quarantineReason"] = "Restricted raw psychological/neuropsychological test protocol quarantined for 3-year local retention. Clinical summary report retained for VA delivery."

            quarantined_ids.append(doc_id)
            stripped_titles.append(title or doc_id)

    # Strip quarantined materials from package evidence lists
    pkg_doc_ids = pack.get("evidenceDocumentIds") or []
    if any(qid in pkg_doc_ids for qid in quarantined_ids):
        pack["evidenceDocumentIds"] = [did for did in pkg_doc_ids if did not in quarantined_ids]

    prep_manifest = pack.get("preparedManifest") or {}
    if isinstance(prep_manifest, dict):
        m_doc_ids = prep_manifest.get("evidenceDocumentIds") or []
        if any(qid in m_doc_ids for qid in quarantined_ids):
            prep_manifest["evidenceDocumentIds"] = [did for did in m_doc_ids if did not in quarantined_ids]

    # Also record quarantine log on package
    pack["quarantinedDocumentIds"] = list(set((pack.get("quarantinedDocumentIds") or []) + quarantined_ids))

    detail = (
        f"Privacy guard active: {len(quarantined_ids)} raw test protocol(s) quarantined for 3-year local storage. Clinical summaries preserved for VA delivery."
        if quarantined_ids
        else "No restricted raw psychological test protocols detected in package evidence."
    )

    return {
        "key": "privacy-strip-raw-psych",
        "ruleId": DELIVERY_RULE_METADATA["privacy-strip-raw-psych"]["ruleId"],
        "label": DELIVERY_RULE_METADATA["privacy-strip-raw-psych"]["label"],
        "status": "passed",
        "passed": True,
        "detail": detail,
        "quarantinedCount": len(quarantined_ids),
        "quarantinedIds": quarantined_ids,
        "strippedTitles": stripped_titles,
    }


# ---------------------------------------------------------------------------
# Gate 3: DBQ PDF Security & Diagnostic Review Verification
# ---------------------------------------------------------------------------

def evaluate_pdf_and_diagnostic_readiness(
    state: dict,
    package_id: str,
    selected_contention_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Gate 3: Verify DBQ PDFs are unlocked and all ordered diagnostic results are reviewed."""
    packages = state.get("resultsPackagesById") or {}
    dbqs = state.get("dbqsById") or {}
    evidence_docs = state.get("evidenceDocumentsById") or {}
    diagnostic_orders = state.get("diagnosticOrdersById") or {}
    diagnostic_results = state.get("diagnosticResultsById") or {}
    contentions = state.get("contentionsById") or {}
    examinations = state.get("examinationsById") or {}
    esrs = state.get("esrsById") or {}

    pack = packages.get(package_id) or {}
    esr_id = str(pack.get("esrId") or "")
    esr = esrs.get(esr_id) or {}

    target_cids = selected_contention_ids if selected_contention_ids is not None else list(pack.get("contentionDeliveries", {}).keys()) or list(esr.get("contentionIds") or [])

    blockers: list[str] = []

    # 1. Verify DBQ PDFs are unlocked & accessible
    for cid in target_cids:
        cont = contentions.get(cid)
        if not cont or cont.get("simulatedDisposition") == "cancelled":
            continue

        linked_dbqs = [d for d in dbqs.values() if cid in (d.get("contentionIds") or [])]
        for dbq in linked_dbqs:
            dbq_id = str(dbq.get("id"))
            # Check DBQ security / lock flags
            if dbq.get("pdfSecurityLocked") or dbq.get("isLocked"):
                blockers.append(f"DBQ '{dbq_id}' PDF file is password-protected or encrypted; accessible PDF required for VA delivery.")

            # Check linked PDF document records
            for doc_id in dbq.get("evidenceDocumentIds") or []:
                doc = evidence_docs.get(doc_id) or {}
                if doc.get("isLocked") or doc.get("securityLocked") or doc.get("isPasswordProtected") or doc.get("pdfLocked"):
                    blockers.append(f"Linked PDF '{doc.get('title', doc_id)}' for DBQ '{dbq_id}' is locked or encrypted.")
                if doc.get("unreadablePageCount", 0) > 0:
                    blockers.append(f"Linked PDF '{doc.get('title', doc_id)}' contains {doc.get('unreadablePageCount')} unreadable/corrupted page(s).")

    # 2. Verify all ordered diagnostic results for these contentions/examinations are reviewed
    for cid in target_cids:
        cont = contentions.get(cid)
        if not cont or cont.get("simulatedDisposition") == "cancelled":
            continue

        # Look up diagnostic orders linked to this contention's requirements/examinations
        req_ids = set(cont.get("examinationRequirementIds") or [])
        linked_orders = [
            order for order in diagnostic_orders.values()
            if order.get("esrId") == esr_id and (
                order.get("contentionId") == cid
                or any(rid in req_ids for rid in (order.get("requirementIds") or []))
            )
        ]

        # Also check examinations linked to this contention
        for exam in examinations.values():
            if exam.get("esrId") == esr_id and cid in (exam.get("contentionIds") or []):
                for oid in exam.get("diagnosticOrderIds") or []:
                    order = diagnostic_orders.get(oid)
                    if order and order not in linked_orders:
                        linked_orders.append(order)

        for order in linked_orders:
            order_id = str(order.get("id"))
            test_name = str(order.get("testName") or order_id)

            # Check if exception was documented
            if order.get("exceptionRecorded") or order.get("status") == "exception-recorded":
                continue

            result_id = order.get("resultId")
            result = diagnostic_results.get(result_id) if result_id else next(
                (r for r in diagnostic_results.values() if r.get("orderId") == order_id),
                None,
            )

            if not result:
                blockers.append(f"Diagnostic test '{test_name}' has no recorded diagnostic result.")
            else:
                status = str(result.get("status") or "")
                reviewed_at = result.get("reviewedAt")
                if status not in {"reviewed", "verified", "accepted", "completed"} and not reviewed_at:
                    blockers.append(f"Diagnostic result for '{test_name}' (Result ID: {result.get('id', result_id)}) has not been reviewed by clinician.")

    passed = len(blockers) == 0
    detail = "All DBQ PDFs verified unlocked and all diagnostic results have documented clinician review." if passed else " ; ".join(blockers)

    return {
        "key": "pdf-security-diagnostic-review",
        "ruleId": DELIVERY_RULE_METADATA["pdf-security-diagnostic-review"]["ruleId"],
        "label": DELIVERY_RULE_METADATA["pdf-security-diagnostic-review"]["label"],
        "status": "passed" if passed else "failed",
        "passed": passed,
        "detail": detail,
        "blockers": blockers,
    }


# ---------------------------------------------------------------------------
# Gate 4: Terminal Contention State & 24h Safety Incident Reporting
# ---------------------------------------------------------------------------

def evaluate_esr_closure_safety_and_terminal_state(
    state: dict,
    esr_id: str,
) -> dict[str, Any]:
    """Gate 4: Block ESR closure if any urgent clinical/safety incident lacks a logged 24h incident report or any contention is not terminal."""
    esrs = state.get("esrsById") or {}
    contentions = state.get("contentionsById") or {}
    diagnostic_results = state.get("diagnosticResultsById") or {}
    qa_findings = state.get("qaFindingsById") or {}
    activities = state.get("activitiesById") or {}
    intake_exceptions = state.get("intakeExceptionsById") or {}

    esr = esrs.get(esr_id) or {}
    if not esr:
        return {
            "key": "terminal-closure-safety-24h",
            "ruleId": DELIVERY_RULE_METADATA["terminal-closure-safety-24h"]["ruleId"],
            "label": DELIVERY_RULE_METADATA["terminal-closure-safety-24h"]["label"],
            "status": "failed",
            "passed": False,
            "detail": f"ESR '{esr_id}' not found in state.",
            "blockers": [f"ESR '{esr_id}' not found."],
        }

    blockers: list[str] = []
    cids = esr.get("contentionIds") or []

    packages = [p for p in (state.get("resultsPackagesById") or {}).values() if p.get("esrId") == esr_id]

    # 1. Every contention must be in terminal state
    for cid in cids:
        cont = contentions.get(cid)
        if not cont:
            continue

        disposition = cont.get("simulatedDisposition") or cont.get("disposition")
        status = cont.get("status")
        rap_confirmed = cont.get("rapConfirmed") is True
        cd = next((p.get("contentionDeliveries", {}).get(cid) for p in packages if (p.get("contentionDeliveries") or {}).get(cid)), None)
        cd_confirmed = bool(
            cd and (
                cd.get("vaReviewOutcome") == "accepted"
                or (cd.get("rapTransmissionStatus") == "sent" and cd.get("receiptConfirmationStatus") == "confirmed")
            )
        )

        is_terminal = (
            disposition in {"accepted", "cancelled", "rap-delivered"}
            or cd_confirmed
            or (status in {"delivered", "completed", "cancelled"} and rap_confirmed)
            or status == "cancelled"
        )

        if not is_terminal:
            blockers.append(
                f"Contention '{cid}' ({cont.get('title', 'Untitled')}) is in non-terminal state '{status}' (disposition: '{disposition}'); RAP confirmation or official cancellation required."
            )

    # 2. Urgent clinical / safety incidents must have logged 24-hour incident report
    # Collect safety incident reports logged in activities
    logged_incident_ids = set()
    for act in activities.values():
        if act.get("esrId") == esr_id:
            action = act.get("action") or ""
            if action in {"incident-reported", "safety-escalation", "24h-incident-report-logged", "safety-incident-report"}:
                logged_incident_ids.add(str(act.get("entityId") or ""))

    # A. Critical diagnostic results
    for r_id, res in diagnostic_results.items():
        if res.get("esrId") == esr_id or any(cid in (res.get("contentionIds") or []) for cid in cids):
            is_critical = bool(
                res.get("isCritical")
                or res.get("criticalAlert")
                or res.get("urgency") == "urgent"
                or res.get("flag") in {"critical", "panic", "distress"}
                or res.get("requires24hIncidentReport")
            )
            if is_critical:
                has_log = (
                    res.get("incidentReportLogged") is True
                    or res.get("incidentReportAt") is not None
                    or r_id in logged_incident_ids
                )
                if not has_log:
                    blockers.append(
                        f"Critical diagnostic finding '{res.get('sourceReference', r_id)}' lacks a logged 24-hour clinical safety incident report."
                    )

    # B. Safety / distress QA findings
    for f_id, finding in qa_findings.items():
        if finding.get("esrId") == esr_id:
            is_safety = bool(
                finding.get("issueCategory") in {"safety-alert", "urgent-clinical", "urgent-safety"}
                or finding.get("severity") == "critical"
                or finding.get("safetyIncident") is True
            )
            if is_safety:
                has_log = (
                    finding.get("incidentReportLogged") is True
                    or finding.get("incidentReportAt") is not None
                    or f_id in logged_incident_ids
                )
                if not has_log:
                    blockers.append(
                        f"Urgent safety finding '{finding.get('title', f_id)}' lacks a logged 24-hour incident report."
                    )

    # C. Distress / safety intake exceptions
    for ex_id, exc in intake_exceptions.items():
        if exc.get("esrId") == esr_id:
            if exc.get("isSafetyIncident") or exc.get("distressFlag"):
                has_log = (
                    exc.get("incidentReportLogged") is True
                    or exc.get("incidentReportAt") is not None
                    or ex_id in logged_incident_ids
                )
                if not has_log:
                    blockers.append(
                        f"Veteran safety distress exception '{exc.get('title', ex_id)}' lacks a logged 24-hour incident report."
                    )

    passed = len(blockers) == 0
    detail = "All contentions confirmed in terminal state and all urgent clinical/safety incident reports verified." if passed else " ; ".join(blockers)

    return {
        "key": "terminal-closure-safety-24h",
        "ruleId": DELIVERY_RULE_METADATA["terminal-closure-safety-24h"]["ruleId"],
        "label": DELIVERY_RULE_METADATA["terminal-closure-safety-24h"]["label"],
        "status": "passed" if passed else "failed",
        "passed": passed,
        "detail": detail,
        "blockers": blockers,
    }


# ---------------------------------------------------------------------------
# Master Delivery Rules Engine
# ---------------------------------------------------------------------------

def run_deterministic_delivery_rules(
    db: Session | None,
    state: dict,
    package_id: str,
    action: str,
    selected_contention_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Execute all applicable Stage 6 deterministic gates and return structured scorecard."""
    results: list[dict[str, Any]] = []

    # Gate 1: Revision Integrity Match
    g1 = evaluate_revision_integrity(state, package_id, selected_contention_ids)
    results.append(g1)

    # Gate 2: Privacy Strip & 3-Year Quarantine
    g2 = sanitize_and_quarantine_raw_psych_materials(state, package_id)
    results.append(g2)

    # Gate 3: PDF Security & Diagnostic Review
    g3 = evaluate_pdf_and_diagnostic_readiness(state, package_id, selected_contention_ids)
    results.append(g3)

    packages = state.setdefault("resultsPackagesById", {})
    pack = packages.get(package_id)
    if pack:
        pack["deliveryGateChecks"] = results

    all_passed = all(r.get("passed", False) for r in results)
    failures = [r["detail"] for r in results if not r.get("passed", False)]

    return {
        "packageId": package_id,
        "action": action,
        "rulesVersion": DELIVERY_RULES_VERSION,
        "passed": all_passed,
        "gateCount": len(results),
        "passedCount": sum(1 for r in results if r.get("passed", False)),
        "checks": results,
        "failures": failures,
    }


def enforce_delivery_gates(
    db: Session | None,
    state: dict,
    action: str,
    args: list[Any],
    actor_id: str,
    actor_role: str,
) -> dict[str, Any]:
    """Authoritative gatekeeper for Stage 6 package validation, RAP transmission, and ESR closure."""
    if actor_role != "staff":
        raise HTTPException(403, "Only authorized VA Delivery staff may execute Stage 6 actions.")

    # 1. ESR Closure Gate
    if action == "closeESR":
        esr_id = str(args[0]) if args else ""
        g4 = evaluate_esr_closure_safety_and_terminal_state(state, esr_id)
        if not g4["passed"]:
            raise HTTPException(422, f"ESR closure blocked by Stage 6 delivery rules: {g4['detail']}")
        return {"gate": "terminal-closure-safety-24h", "esrId": esr_id, "status": "passed"}

    # 2. Package Validation / Preparation / RAP Transmission Gates
    if action in {"validateResultsPackage", "prepareResultsPackage", "uploadContentionDocuments", "sendContentionRap"}:
        pkg_id = str(args[0]) if args else ""
        selected_cids = (
            [str(c) for c in (args[1] or [])]
            if action in {"uploadContentionDocuments", "sendContentionRap"} and len(args) > 1 and isinstance(args[1], list)
            else None
        )

        evaluation = run_deterministic_delivery_rules(db, state, pkg_id, action, selected_cids)
        if not evaluation["passed"]:
            reasons = " ; ".join(evaluation["failures"])
            raise HTTPException(422, f"Stage 6 Delivery Gate failure: {reasons}")

        return {
            "gate": "delivery-gates",
            "packageId": pkg_id,
            "status": "passed",
            "passedGates": evaluation["passedCount"],
        }

    return {}
