import hashlib
import logging
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal, retry_database_transaction
from app.models import CaseOrganization, OutboxJob
from app.security.audit.capture import worker_event
from app.security.ai.policy import COMMON_PERMISSIONS, OPERATIONS
from app.security.ai.runtime import execution_scope, external_provider_configured, publication_allowed
from app.security.documents.scanner import ScanStatus
from app.security.documents.storage import (
    InspectedDocument,
    inspect_original,
    store_original,
    verified_original,
)
from app.security.errors import PublicError, SecurityRejection
from app.services.intake_common import example_claimant
from app.services.intake_processing import (
    DocumentProcessingError,
    process_document,
    retry_ai_summaries_for_document,
    merge_summary_refresh,
)
from app.services.job_leases import claim_next, lease_active, lock_job
from app.services.intake_view import (
    EVIDENCE_CATEGORIES,
    READABLE_EVIDENCE_BLOCKER,
    has_intake_evidence,
    quarantine_reasons,
    exception_reasons,
    remaining_issue_holds,
    with_intake_views,
)
from app.services.workspace_store import get_state, save_next_state

TASK_NAME = "intake.process_document"
TRIAGE_TASK_NAME = "triage.prepare_case"
QA_TASK_NAME = "qa.audit_report"
logger = logging.getLogger(__name__)


def timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def record(record_id: str, now: str) -> dict:
    return {"id": record_id, "version": 1, "createdAt": now, "updatedAt": now}


def touch(row: dict, now: str, **changes) -> None:
    row.update(changes, version=row.get("version", 0) + 1, updatedAt=now)


def activity(state: dict, esr_id: str, object_id: str, action: str, actor: str, now: str) -> None:
    key = f"activity-{uuid4()}"
    state["activitiesById"][key] = {
        "id": key, "esrId": esr_id, "entityId": object_id, "at": now,
        "actorId": actor, "action": action,
        "entityType": "esr" if esr_id == object_id else "evidence-document",
    }


def refresh_intake_work(state: dict, esr_id: str, now: str) -> None:
    esr = state["esrsById"][esr_id]
    previous = state["workItemsById"]
    state["workItemsById"] = {key: item for key, item in previous.items()
                             if item["esrId"] != esr_id or item["stage"] not in {"Intake", "Medical Triage"}}

    def add_work(key: str, entity_id: str, entity_type: str, stage: str, title: str,
                 status: str, blockers: list[str]) -> None:
        row = {**record(key, now), "esrId": esr_id, "entityId": entity_id,
               "entityType": entity_type, "stage": stage, "title": title, "status": status,
               "priority": esr.get("priority", "routine"), "blockingReasons": blockers,
               "assignedTo": esr.get("assignedTeamId")}
        if key in previous:
            row.update(createdAt=previous[key]["createdAt"], version=previous[key]["version"] + 1)
        state["workItemsById"][key] = row

    if esr.get("workflowClosedAt"):
        return
    if esr["intakeStatus"] in {"ready-for-triage", "completed"}:
        for key in esr["contentionIds"]:
            item = state["contentionsById"][key]
            if item.get("simulatedDisposition") == "cancelled":
                continue
            status = {"awaiting-review": "queued", "in-review": "in-progress",
                      "clarification-required": "blocked"}.get(item["status"])
            if status:
                blockers = [item["clarificationReason"]] if item.get("clarificationReason") else []
                add_work(f"work-medical-triage-{key}", key, "contention", "Medical Triage",
                         item["title"], status, blockers)
        return

    blockers = [issue.get("title") or issue.get("detail") or "Intake exception"
                for issue in state["intakeExceptionsById"].values()
                if issue["esrId"] == esr_id and issue["status"] == "open"]
    if esr.get("receiptStatus") != "received" or not esr.get("aepRecordedAt"):
        blockers.append("Record the ESR receipt and AEP acknowledgement")
    documents = [state["evidenceDocumentsById"][key] for key in esr["evidenceDocumentIds"]
                 if key in state["evidenceDocumentsById"]]
    if any(quarantine_reasons(doc) for doc in documents):
        blockers.append("Document review required before Intake validation")
    pending_upload = any(item["classificationStatus"] in {"queued", "processing"} for item in documents)
    if not pending_upload and not has_intake_evidence(state, esr, documents):
        blockers.append(READABLE_EVIDENCE_BLOCKER)
    add_work(f"work-intake-{esr_id}", esr_id, "esr", "Intake",
             "Review intake handoff" if blockers else "Process source documents" if pending_upload else "Validate received ESR",
             "blocked" if blockers else "in-progress" if pending_upload else "queued", blockers)


def save_state(db: Session, state: dict, esr_id: str) -> dict:
    from app.services.workspace_store import get_snapshot
    snapshot = get_snapshot(db)
    revision = snapshot.revision if snapshot else state.get("revision", 0)
    now = timestamp()
    refresh_intake_work(state, esr_id, now)
    state.update(revision=revision + 1, updatedAt=now)
    save_next_state(db, revision, state)
    return state


def add_case(state: dict, name: str | None, titles: list[str], actor: str, now: str, *, is_simulated: bool = True) -> dict:
    esr_id = f"esr-local-{uuid4().hex[:12]}"
    example = name is None
    if name is None:
        name, initials = example_claimant(esr_id)
    else:
        initials = "".join(word[0].upper() for word in name.split()[:2])
    veteran_id = esr_id.replace("esr-", "vet-", 1)
    reference = f"LOCAL-AEP-{esr_id.removeprefix('esr-local-').upper()}"
    facility = next(iter(state["facilitiesById"].values()), {})
    state["veteransById"][veteran_id] = {
        **record(veteran_id, now), "displayName": name or "",
        "initials": initials,
        "claimIdentifier": f"SYN-{esr_id[-12:].upper()}" if is_simulated else esr_id.upper(),
        "serviceGroup": "", "homeFacilityId": facility.get("id", ""),
        "city": facility.get("city", ""), "stateCode": facility.get("stateCode", ""),
        "postalCode": facility.get("postalCode", ""),
        "accessibilityNeeds": [],
    }
    contention_ids = []
    for position, title in enumerate(titles, 1):
        item_id = f"{esr_id}-contention-{position}"
        contention_ids.append(item_id)
        state["contentionsById"][item_id] = {
            **record(item_id, now), "esrId": esr_id, "title": title,
            "status": "awaiting-review", "evidenceDocumentIds": [],
            "examinationRequirementIds": [], "simulatedDisposition": "pending",
        }
    esr = {
        **record(esr_id, now), "veteranId": veteran_id, "receivedAt": now,
        "dueAt": (datetime.now(UTC) + timedelta(days=21)).isoformat(),
        "contentionIds": contention_ids, "evidenceDocumentIds": [], "priority": "routine",
        "sourceReference": esr_id.upper(), "externalState": "not-enabled",
        "specialInstructions": "",
        "isSimulated": is_simulated,
        "receiptStatus": "received", "receiptReference": reference, "aepRecordedAt": now,
        "intakeStatus": "processing",
    }
    if example:
        esr["intakeOrigin"] = "example"
    state["esrsById"][esr_id] = esr
    activity(state, esr_id, esr_id, "esr-received", actor, now)
    activity(state, esr_id, esr_id, "intake-aep-recorded", actor, now)
    return esr


def queue_document(db: Session, state: dict, esr: dict, filename: str, content: bytes,
                   now: str, *, actor_id: str, inspection: InspectedDocument | None = None) -> str:
    digest = hashlib.sha256(content).hexdigest()
    documents = state["evidenceDocumentsById"]
    existing_id = next((item for item in esr["evidenceDocumentIds"] if documents.get(item, {}).get("sourceHash") == digest), None)

    doc_id = f"doc-{uuid4()}"
    existing_title = documents.get(existing_id, {}).get("title", "an existing document") if existing_id else None
    is_duplicate = bool(existing_id)

    documents[doc_id] = {
        **record(doc_id, now),
        "esrId": esr["id"],
        "title": filename,
        "category": documents.get(existing_id, {}).get("category", "other") if is_duplicate else "other",
        "sourceReference": filename,
        "sourceHash": digest,
        "pageCount": documents.get(existing_id, {}).get("pageCount", 1) if is_duplicate else 0,
        "classifiedPageCount": documents.get(existing_id, {}).get("classifiedPageCount", 1) if is_duplicate else 0,
        "unreadablePageCount": 0,
        "classificationStatus": "needs-human-review" if is_duplicate else "queued",
        "isDuplicate": is_duplicate,
        "duplicateOf": existing_title if is_duplicate else None,
        "contentionIds": list(esr["contentionIds"]),
        "processing": {
            "provider": settings.intake_provider,
            "status": "completed" if is_duplicate else "queued",
            "ocrPending": False if is_duplicate else filename.lower().endswith((".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp")),
        },
    }
    if db is not None:
        if inspection is None:
            inspection = inspect_original(filename, content, synthetic=False)
        if inspection.content != content or inspection.filename != filename:
            raise SecurityRejection(409, "document_substitution", "The inspected document changed.")
        documents[doc_id]["security"] = store_original(db, inspection, doc_id, esr["id"], actor_id)
    touch(esr, now, evidenceDocumentIds=[*esr["evidenceDocumentIds"], doc_id],
          intakeStatus="requires-attention" if is_duplicate else "processing")
    for contention_id in esr["contentionIds"]:
        contention = state["contentionsById"][contention_id]
        touch(contention, now, evidenceDocumentIds=[*contention["evidenceDocumentIds"], doc_id])
    from app.services.qa_rules import invalidate_stale_qa_reviews
    from app.services.triage import invalidate_stale_triage_plans
    invalidate_stale_triage_plans(state, esr["id"], now, f"New evidence document '{filename}' queued; re-triage required.")
    invalidate_stale_qa_reviews(state, esr["id"], now, f"New evidence document '{filename}' queued in Intake.", affected_doc_ids={doc_id})

    if is_duplicate:
        # Create an actionable exception for staff review as required by the Stage 1 specification
        issue_id = f"issue-{doc_id}-duplicate"
        state["intakeExceptionsById"][issue_id] = {
            **record(issue_id, now),
            "esrId": esr["id"],
            "documentId": doc_id,
            "duplicateOfDocumentId": existing_id,
            "title": f"Duplicate Document: {filename}",
            "detail": f"File '{filename}' has an identical checksum (SHA-256) to '{existing_title}' already linked to this ESR. Staff review or exclusion required.",
            "status": "open",
            "kind": "duplicate-document",
            "sourceReference": filename,
        }
        return doc_id

    db.add(OutboxJob(id=doc_id.removeprefix("doc-"), task_name=TASK_NAME, status="queued", payload={
        "documentId": doc_id, "sha256": digest,
        "esrId": esr["id"],
        "authorizedActor": actor_id,
        "authorizedPermissions": ["document:upload"],
    }))
    return doc_id


def claim_job() -> tuple[str, str, str, dict] | None:
    def claim_transaction():
        with SessionLocal() as db, db.begin():
            claimed = claim_next(db, (TASK_NAME, TRIAGE_TASK_NAME, QA_TASK_NAME))
            if claimed:
                worker_event(db, "lease_acquired", claimed[0], claimed[3], status="running")
            return claimed

    return retry_database_transaction(claim_transaction)


def finish_job(job_id: str, lease: str, document_id: str, result: dict) -> None:
    for _ in range(4):
        with SessionLocal() as db:
            job = lock_job(db, job_id, lease)
            if not job:
                return
            state = get_state(db)
            doc = state["evidenceDocumentsById"].get(document_id)
            if doc is None:
                job.status = "completed"
                db.commit()
                return
            esr = state["esrsById"][doc["esrId"]]
            if (doc.get("isExcluded") or document_id not in esr["evidenceDocumentIds"]
                    or not background_job_authorized(db, job.payload or {}, esr["id"]) or not publication_allowed()):
                job.status = "blocked"
                db.commit()
                return
            try:
                verified_original(db, document_id, esr["id"], (job.payload or {}).get("sha256", ""), doc=doc)
            except SecurityRejection:
                job.status = "blocked"
                db.commit()
                return
            now = timestamp()
            mismatch = result.get("quality", {}).get("claimantMatch") == "mismatch"
            suspicious = result.get("aiContentStatus") == "human-review-required"
            sections = result.get("sections", [])
            if doc.get("classificationSource") == "staff_verified" and len(sections) == 1:
                section = sections[0]
                section.update(category=doc["category"], classificationSource="staff_verified", lowConfidenceFallback=False)
                section["issues"] = [v for v in section.get("issues", []) if not v.startswith("LOW_CONFIDENCE_FALLBACK")]
                section["actionRequired"] = bool(section["issues"])
                section["status"] = "needs-human-review" if section["issues"] else "indexed"
                clear_reason(section, "LOW_CONFIDENCE_FALLBACK")
                result.update(category=doc["category"], classificationSource="staff_verified", lowConfidenceFallback=False)
                clear_reason(result, "LOW_CONFIDENCE_FALLBACK")
                clear_reason(result.setdefault("quality", {}), "LOW_CONFIDENCE_FALLBACK")
            low_conf = bool(result.get("lowConfidenceFallback"))
            reason_codes = list(dict.fromkeys(result.get("reasonCodes") or []))
            if result.get("unreadablePages") and "OCR_TEXT_EMPTY" not in reason_codes:
                reason_codes.append("OCR_TEXT_EMPTY")
            if mismatch and "CLAIMANT_MISMATCH" not in reason_codes:
                reason_codes.append("CLAIMANT_MISMATCH")
            needs_review = bool(
                result.get("error") or result.get("unreadablePages") or mismatch or suspicious
                or (low_conf and len(sections) <= 1)
            )
            classification_review = any(section.get("lowConfidenceFallback") for section in sections)
            facts = {
                "provider": result.get("provider", settings.intake_provider),
                "status": "needs-review" if needs_review or classification_review else "indexed",
                "finishedAt": now,
            }
            for key in (
                "summary", "error", "retryable", "aiUnavailable", "reasonCodes",
                "lowConfidenceFallback", "classificationSource",
                "extractionMethod", "ocrApplied", "ocrConfidence",
            ):
                if key in result:
                    facts[key] = result[key]
            classification_source = result.get("classificationSource") or ("deterministic_fallback" if result.get("provider") in (None, "", "local", "none") else "primary_llm")
            facts["classificationSource"] = classification_source
            if reason_codes:
                facts["reasonCodes"] = reason_codes
            if "OCR_TEXT_EMPTY" in reason_codes:
                facts["retryable"] = True
            pages = result.get("excerpts", [])
            facts["sources"] = pages
            if result.get("allPages"):
                facts["allPages"] = result["allPages"]
            excerpts = [
                {"id": f"{document_id}-{key}-{page['page']}", "pageNumber": page["page"],
                 "contentionId": key, "text": page["text"]}
                for page in pages for key in doc["contentionIds"]
            ]
            touch(doc, now, processing=facts, category=result.get("category", "other"),
                  classificationSource=classification_source,
                  aiContentStatus=result.get("aiContentStatus", "eligible"),
                  pageCount=result.get("pageCount", 0), classifiedPageCount=result.get("readablePages", 0),
                  unreadablePageCount=result.get("unreadablePages", 0), syntheticExcerpts=excerpts,
                  sections=sections, quality=result.get("quality", {}),
                  extractedData=result.get("extractedData", {}),
                  classificationStatus="needs-human-review" if needs_review or classification_review else "indexed")
            issue_id = f"issue-{document_id}-processing"
            issues = state["intakeExceptionsById"]
            # Retire obsolete worker findings after a successful new inspection.
            # Current findings below are reopened with their fresh reasons.
            for previous in issues.values():
                if (previous.get("documentId") == document_id and previous.get("esrId") == esr["id"]
                        and previous["id"].startswith(f"issue-{document_id}-sec-")
                        and previous["status"] in {"open", "escalated"}):
                    touch(previous, now, status="resolved", resolution="Source reprocessed.")
            if needs_review:
                unreadable_msg = result.get("error") or f"{doc['unreadablePageCount']} page(s) have no readable text layer."
                detail_msg = (
                    "Document text requires staff review before model processing." if suspicious else
                    "Claimant identity mismatch flagged in document text." if mismatch else
                    f"OCR_TEXT_EMPTY: {unreadable_msg}" if (result.get("unreadablePages") or "OCR_TEXT_EMPTY" in reason_codes) else
                    "LOW_CONFIDENCE_FALLBACK: Header and form rules could not determine the category; staff verification or reclassification is required." if low_conf else
                    unreadable_msg
                )
                issues[issue_id] = {
                    **record(issue_id, now), "esrId": esr["id"], "documentId": document_id,
                    "title": "Document requires staff review", "status": "open", "sourceReference": doc["sourceReference"],
                    "kind": "metadata-incomplete" if (mismatch or low_conf) else "unreadable-pages" if doc["unreadablePageCount"] else "metadata-incomplete",
                    "reasonCodes": reason_codes,
                    **({"reasonCode": reason_codes[0]} if reason_codes else {}),
                    "detail": detail_msg,
                }
            elif issue_id in issues:
                touch(issues[issue_id], now, status="resolved", resolution="Document successfully reprocessed.")

            # Generate granular segment-level exceptions for multi-document eFolders
            for sec in sections:
                sec_id = sec.get("sectionId", "")
                if sec.get("lowConfidenceFallback") and len(sections) > 1:
                    sec_issue_id = f"issue-{document_id}-{sec_id}-classification"
                    issues[sec_issue_id] = {
                        **record(sec_issue_id, now), "esrId": esr["id"], "documentId": document_id,
                        "title": "Document section requires classification review", "status": "open",
                        "sourceReference": doc["sourceReference"], "kind": "metadata-incomplete",
                        "sectionId": sec_id, "reasonCode": "LOW_CONFIDENCE_FALLBACK",
                        "detail": f"Confirm the category of the report starting on page {sec['startPage']}.",
                    }
                if sec.get("isDuplicate"):
                    sec_issue_id = f"issue-{document_id}-{sec_id}-duplicate"
                    issues[sec_issue_id] = {
                        **record(sec_issue_id, now), "esrId": esr["id"], "documentId": document_id,
                        "title": f"Duplicate Record: {sec['title']} (p. {sec['startPage']})", "status": "open",
                        "sourceReference": sec.get("sourceReference") or doc["sourceReference"],
                        "kind": "metadata-incomplete",
                        "detail": f"Page {sec['startPage']} ({sec['title']}) is an exact duplicate of {sec.get('duplicateOf', 'an earlier record')}. Staff review or exclusion required.",
                    }
                if sec.get("wrongPatient"):
                    sec_issue_id = f"issue-{document_id}-{sec_id}-mismatch"
                    issues[sec_issue_id] = {
                        **record(sec_issue_id, now), "esrId": esr["id"], "documentId": document_id,
                        "sectionId": sec_id, "reasonCode": "CLAIMANT_MISMATCH",
                        "title": f"Claimant Mismatch: {sec['title']} (p. {sec['startPage']})", "status": "open",
                        "sourceReference": sec.get("sourceReference") or doc["sourceReference"],
                        "kind": "metadata-incomplete",
                        "detail": f"Page {sec['startPage']} identifies a different claimant name/identifier in document text. Quarantine or staff verification required.",
                    }
                if sec.get("readabilityScore", 100) == 0 or sec.get("unreadable"):
                    sec_issue_id = f"issue-{document_id}-{sec_id}-unreadable"
                    issues[sec_issue_id] = {
                        **record(sec_issue_id, now), "esrId": esr["id"], "documentId": document_id,
                        "sectionId": sec_id, "reasonCode": "OCR_TEXT_EMPTY",
                        "title": f"Unreadable Scanned Content: {sec['title']} (p. {sec['startPage']})", "status": "open",
                        "sourceReference": sec.get("sourceReference") or doc["sourceReference"],
                        "kind": "unreadable-pages",
                        "detail": f"Page {sec['startPage']} has no readable text layer or OCR confidence is below threshold. Upload readable copy or review manually.",
                    }
            pending = any(state["evidenceDocumentsById"][item]["classificationStatus"] in {"queued", "processing"}
                          for item in esr["evidenceDocumentIds"])
            touch(esr, now, intakeStatus="processing" if pending else "requires-attention")
            from app.services.qa_rules import invalidate_stale_qa_reviews
            from app.services.triage import invalidate_stale_triage_plans
            invalidate_stale_triage_plans(state, esr["id"], now, f"Document '{doc.get('title', document_id)}' updated; re-triage required.")
            invalidate_stale_qa_reviews(state, esr["id"], now, f"Evidence document '{doc.get('title', document_id)}' updated in Intake.", affected_doc_ids={document_id})
            activity(state, esr["id"], document_id, "intake-document-reviewed", "intake-worker", now)
            try:
                save_state(db, state, esr["id"])
            except HTTPException as exc:
                if exc.status_code != 409:
                    raise
                continue
            changed = db.execute(update(OutboxJob).where(OutboxJob.id == job_id, OutboxJob.status == lease)
                                 .values(status="failed" if result.get("retryable") else "completed"))
            if changed.rowcount == 1 and lease_active(lease):
                worker_event(db, "document_job_finished", job_id, job.payload or {},
                             status="failed" if result.get("retryable") else "completed")
                db.commit()
            return
    logger.warning("Intake processing result will retry after the job lease expires.")


def finish_summary_refresh(job_id: str, lease: str, result: dict | None) -> None:
    from app.services.qa_rules import invalidate_stale_qa_reviews
    from app.services.triage import invalidate_stale_triage_plans

    for _ in range(4):
        with SessionLocal() as db:
            job = lock_job(db, job_id, lease)
            if not job:
                return
            payload = job.payload
            esr_id, document_id = payload["esrId"], payload["documentId"]
            state = get_state(db, initialize=False)
            doc = state["evidenceDocumentsById"].get(document_id)
            if (not doc or doc.get("isExcluded") or document_id not in state["esrsById"].get(esr_id, {}).get("evidenceDocumentIds", [])
                    or not background_job_authorized(db, payload, esr_id) or not publication_allowed()):
                status = "blocked"
            elif result is None:
                status = "failed"
            else:
                try:
                    verified_original(db, document_id, esr_id, payload["sha256"], doc=doc, disclosure=True)
                except SecurityRejection:
                    status = "blocked"
                else:
                    now = timestamp()
                    changed = merge_summary_refresh(doc, result)
                    if not changed:
                        if not lease_active(lease):
                            return
                        job.status = "failed" if result["updates"] else "completed"
                        worker_event(db, "document_summary_refreshed", job_id, payload, status=job.status)
                        db.commit()
                        return
                    doc["processing"].update(finishedAt=now, aiUnavailable=False, retryable=False)
                    touch(doc, now)
                    note = "Intake evidence summary was refreshed."
                    invalidate_stale_triage_plans(state, esr_id, now, note)
                    invalidate_stale_qa_reviews(state, esr_id, now, note, affected_doc_ids={document_id})
                    try:
                        revision = state["revision"]
                        refresh_intake_work(state, esr_id, now)
                        state.update(revision=revision + 1, updatedAt=now)
                        save_next_state(db, revision, state)
                    except HTTPException as exc:
                        if exc.status_code != 409:
                            raise
                        continue
                    status = "completed"
            if lease_active(lease):
                job.status = status
                worker_event(db, "document_summary_refreshed", job_id, payload, status=status)
                db.commit()
            return


def background_job_authorized(db: Session, payload: dict, esr_id: str, *, state: dict | None = None) -> bool:
    from app.core.security import CurrentUser
    from app.security.authorization import require_case_access, staff_workspace_snapshot
    from starlette.exceptions import HTTPException as StarletteHTTPException

    actor_id = payload.get("authorizedActor")
    permissions = staff_workspace_snapshot(str(actor_id)) if actor_id else None
    required = set(payload.get("authorizedPermissions") or [])
    if permissions is None or not required.issubset(permissions):
        return False
    try:
        principal = CurrentUser(user_id=str(actor_id), display_name="", role="staff",
                                permissions=permissions)
        require_case_access(db, principal, esr_id, state if state is not None else get_state(db, initialize=False))
    except (PublicError, StarletteHTTPException):
        return False
    return True


def worker_evidence_manifest(
    db: Session, payload: dict, esr_id: str, *, disclosure=False, state: dict | None = None,
) -> dict | None:
    from app.security.documents.access import evidence_scope
    from app.security.request_context import request_id

    snapshot = state if state is not None else get_state(db, initialize=False)

    def check_case(case_id):
        if not background_job_authorized(db, payload, case_id, state=snapshot):
            raise SecurityRejection(404, "case_access_denied", "Case not found.")

    try:
        return evidence_scope(db, snapshot, esr_id, check_case, disclosure=disclosure)
    except SecurityRejection as exc:
        logger.warning("Worker evidence rejected. reason=%s request_id=%s", exc.reason, request_id.get())
        return None


def worker_evidence_allowed(
    db: Session, payload: dict, esr_id: str, *, disclosure=False, state: dict | None = None,
) -> bool:
    return worker_evidence_manifest(db, payload, esr_id, disclosure=disclosure, state=state) is not None


def enqueue_triage_job(db: Session, esr_id: str, *, actor_id: str, force: bool = False,
                       evidence_digest: str = "") -> bool:
    """Idempotently enqueue a Stage 2 triage preparation job unless an active one is already queued/running."""
    from app.services.triage_store import register_or_reuse_triage_job

    active_jobs = db.execute(
        select(OutboxJob).where(
            OutboxJob.task_name == TRIAGE_TASK_NAME,
            or_(OutboxJob.status == "queued", OutboxJob.status.like("run:%")),
        )
    ).scalars().all()
    for existing in active_jobs:
        payload = existing.payload or {}
        if payload.get("esrId") == esr_id and (not evidence_digest or payload.get("evidenceDigest") == evidence_digest):
            register_or_reuse_triage_job(db, esr_id, evidence_digest or str(payload.get("evidenceDigest") or ""))
            return False
    register_or_reuse_triage_job(db, esr_id, evidence_digest)
    db.add(OutboxJob(
        task_name=TRIAGE_TASK_NAME,
        status="queued",
        payload={
            "esrId": esr_id,
            "force": force,
            "attempts": 0,
            "maxAttempts": 3,
            "evidenceDigest": evidence_digest,
            "authorizedActor": actor_id,
            "authorizedPermissions": ["intake:validate"],
        },
    ))
    return True


def finish_triage_job(job_id: str, lease: str, esr_id: str, *, force: bool = False) -> None:

    from app.services.triage_pipeline import run_triage_pipeline_for_state, triage_ai_attempted
    from app.services.triage_store import (
        compute_current_esr_digest,
        esr_triage_lock,
        finalize_triage_job,
        merge_stage2_result_into_state,
        persist_stage2_normalized,
        register_or_reuse_triage_job,
    )

    with esr_triage_lock(esr_id):
        # Step 1: Mark processing state visible to UI immediately & record DB job
        expected_digest = ""
        triage_job_id = ""
        for _ in range(4):
            with SessionLocal() as db:
                job = lock_job(db, job_id, lease)
                if not job:
                    return
                state = get_state(db)
                esr = state["esrsById"].get(esr_id)
                if esr is None:
                    job.status = "completed"
                    db.commit()
                    return
                expected_digest = compute_current_esr_digest(state, esr_id)
                existing_proc = esr.get("triageProcessing") or {}
                existing_dossier = (state.get("triageDossiersByEsrId") or {}).get(esr_id)
                if (
                    not force
                    and existing_proc.get("status") == "completed"
                    and existing_dossier
                    and existing_dossier.get("sourceDigest") == expected_digest
                    and (not external_provider_configured() or triage_ai_attempted(esr, existing_dossier))
                ):
                    job.status = "completed"
                    db.commit()
                    return
                triage_job, _ = register_or_reuse_triage_job(db, esr_id, expected_digest, worker_lease=lease)
                triage_job_id = triage_job.job_id
                now = timestamp()
                touch(esr, now, triageProcessing={"status": "processing", "startedAt": now, "evidenceDigest": expected_digest})
                try:
                    save_state(db, state, esr_id)
                    db.commit()
                    break
                except HTTPException as exc:
                    if exc.status_code != 409:
                        raise
                    db.rollback()

        else:
            return

        # Step 2: Run Stage 2 NLP + Search + Rules + LLM ONCE outside DB write lock
        with SessionLocal() as db:
            job = lock_job(db, job_id, lease)
            payload = dict(job.payload or {}) if job else {}
            if not job:
                return
            computed_state = get_state(db, initialize=False)
            if not background_job_authorized(db, payload, esr_id, state=computed_state):
                job.status = "blocked"
                db.commit()
                return
        expected_digest = expected_digest or compute_current_esr_digest(computed_state, esr_id)
        allow_llm = external_provider_configured()
        # This request-local snapshot is detached. Only the checked ESR result is merged back.
        try:
            dossier = run_triage_pipeline_for_state(computed_state, esr_id, allow_llm=allow_llm, force=force)
        except Exception as exc:
            logger.warning("Stage 2 triage job failed (%s).", type(exc).__name__)
            with SessionLocal() as db:
                job = lock_job(db, job_id, lease)
                if not job:
                    return
                payload = dict(job.payload or {})
                state = get_state(db, initialize=False)
                if not worker_evidence_allowed(db, payload, esr_id, state=state) or not publication_allowed():
                    job.status = "blocked"
                    if triage_job_id:
                        finalize_triage_job(db, triage_job_id, "blocked",
                                            last_error="Authorization revoked before result persistence.")
                    db.commit()
                    return
                attempts = int(payload.get("attempts", 0)) + 1
                max_attempts = int(payload.get("maxAttempts", 3))
                payload["attempts"] = attempts
                payload["lastError"] = "Triage preparation could not be completed."
                job.payload = payload
                if triage_job_id:
                    finalize_triage_job(db, triage_job_id, "failed" if attempts >= max_attempts else "queued",
                                        last_error=payload["lastError"])
                if attempts < max_attempts:
                    backoff_sec = min(300, 15 * (2 ** (attempts - 1)))
                    job.status = f"run:{int(time.time()) + backoff_sec:010d}"
                else:
                    job.status = "dead-letter"
                    if esr := state.get("esrsById", {}).get(esr_id):
                        now = timestamp()
                        touch(esr, now, triageProcessing={
                            "status": "failed",
                            "failedAt": now,
                            "error": payload["lastError"],
                            "retryable": True,
                        })
                        try:
                            save_state(db, state, esr_id)
                        except HTTPException:
                            pass
                db.commit()
            return

        # Step 3: Atomic merge onto latest snapshot state (checks evidence version unchanged; never re-runs LLM)
        for _ in range(5):
            with SessionLocal() as db:
                job = lock_job(db, job_id, lease)
                if not job:
                    return
                payload = dict(job.payload or {})
                state = get_state(db, initialize=False)
                if not worker_evidence_allowed(db, payload, esr_id, state=state) or not publication_allowed():
                    job.status = "blocked"
                    if triage_job_id:
                        finalize_triage_job(db, triage_job_id, "blocked", last_error="Authorization revoked before result persistence.")
                    db.commit()
                    return
                actor = str(payload.get("authorizedActor") or "")
                esr = state["esrsById"].get(esr_id)
                if esr is None:
                    if triage_job_id:
                        finalize_triage_job(db, triage_job_id, "completed")
                    job.status = "completed"
                    db.commit()
                    return
                now = timestamp()
                current_digest = compute_current_esr_digest(state, esr_id)
                evidence_changed = bool(expected_digest and current_digest and current_digest != expected_digest)
                merge_stage2_result_into_state(state, esr_id, computed_state, dossier, now, mark_stale=evidence_changed)
                if dossier:
                    esr_facts = [
                        row for row in (computed_state.get("clinicalFactsById") or {}).values()
                        if row.get("esrId") == esr_id
                    ]
                    persist_stage2_normalized(
                        db,
                        esr_id,
                        dossier,
                        esr_facts,
                        document_count=len(esr.get("evidenceDocumentIds") or []),
                        is_stale=evidence_changed,
                    )
                    activity(
                        state,
                        esr_id,
                        esr_id,
                        "triage-dossier-stale" if evidence_changed else "triage-dossier-prepared",
                        "triage-worker",
                        now,
                    )
                if triage_job_id:
                    finalize_triage_job(db, triage_job_id, "stale" if evidence_changed else "completed")
                if evidence_changed:
                    enqueue_triage_job(db, esr_id, actor_id=actor, force=True, evidence_digest=current_digest)
                try:
                    save_state(db, state, esr_id)
                except HTTPException as exc:
                    if exc.status_code != 409:
                        raise
                    db.rollback()
                    continue
                changed = db.execute(update(OutboxJob).where(OutboxJob.id == job_id, OutboxJob.status == lease)
                                     .values(status="completed"))
                if changed.rowcount == 1 and lease_active(lease):
                    worker_event(db, "triage_job_finished", job_id, payload, status="completed")
                    db.commit()
                return


def process_next_job() -> bool:
    claimed = claim_job()
    if not claimed:
        return False
    job_id, task_name, lease, payload = claimed
    esr_id = str(payload.get("esrId") or "")
    if task_name == QA_TASK_NAME:
        with SessionLocal() as db:
            review = (get_state(db, initialize=False).get("qaReviewsById") or {}).get(str(payload.get("reviewId") or "")) or {}
            esr_id = str(review.get("esrId") or esr_id)
    actor_id = payload.get("authorizedActor")
    original = None
    from app.security.documents.access import evidence_context_version

    source_version = ""
    organization = None
    with SessionLocal() as db:
        state = get_state(db, initialize=False) if esr_id else {}
        authorized = bool(esr_id and background_job_authorized(db, payload, esr_id, state=state))
        if authorized:
            org = db.get(CaseOrganization, esr_id)
            organization = org.organization_id if org else None
            source_version = evidence_context_version(state, esr_id)
            try:
                if task_name == TASK_NAME:
                    doc = (state.get("evidenceDocumentsById") or {}).get(payload.get("documentId")) or {}
                    original = verified_original(
                        db, payload["documentId"], esr_id, payload.get("sha256", ""), doc=doc,
                    )
                else:
                    authorized = worker_evidence_allowed(db, payload, esr_id, state=state)
            except SecurityRejection as exc:
                logger.warning("Document security blocked worker job (%s).", exc.reason)
                authorized = False
    if not authorized:
        with SessionLocal() as db:
            job = lock_job(db, job_id, lease)
            if job:
                job.status = "blocked"
                worker_event(db, "job_authorization_denied", job_id, payload, status="blocked")
                db.commit()
        from app.security.authentication_events import auth_event
        auth_event("background_job_authorization_denied", "job_authority_missing_or_revoked",
                   str(actor_id) if actor_id else None, outcome="failure")
        return True
    from app.security.privacy_model import (
        model_case_allowed,
        model_privacy_scope,
        practice_triage_summary_allowed,
    )

    case = (state.get("esrsById") or {}).get(esr_id) or {}
    practice_only = task_name == TRIAGE_TASK_NAME and practice_triage_summary_allowed(case)
    operation = {
        TASK_NAME: "intake.extract_document",
        TRIAGE_TASK_NAME: "triage.prepare_dossier",
        QA_TASK_NAME: "qa.audit_report",
    }[task_name]
    if practice_only:
        operation = "triage.summarize_practice"

    def still_authorized() -> bool:
        from app.security.authorization import staff_workspace_snapshot

        with SessionLocal() as db:
            job = db.get(OutboxJob, job_id)
            if job is None or job.status != lease or not lease_active(lease):
                return False
            latest_payload = job.payload or {}
            if latest_payload != payload:
                return False
            state = get_state(db, initialize=False)
            if not background_job_authorized(db, latest_payload, esr_id, state=state):
                return False
            permissions = staff_workspace_snapshot(str(actor_id)) or frozenset()
            latest_org = db.get(CaseOrganization, esr_id)
            if latest_org is None or latest_org.organization_id != organization:
                return False
            required = COMMON_PERMISSIONS | {OPERATIONS[operation].permission}
            if not required <= permissions:
                return False
            latest_case = (state.get("esrsById") or {}).get(esr_id) or {}
            if practice_only and not practice_triage_summary_allowed(latest_case):
                return False
            if not practice_only and not model_case_allowed(state, esr_id):
                return False
            if evidence_context_version(state, esr_id) != source_version:
                return False
            try:
                if task_name == QA_TASK_NAME and (
                    ((state.get("qaReviewsById") or {}).get(payload.get("reviewId")) or {}).get("esrId")
                    != esr_id
                ):
                    return False
                if task_name == TASK_NAME:
                    doc = (state.get("evidenceDocumentsById") or {}).get(payload.get("documentId")) or {}
                    verified_original(db, payload["documentId"], esr_id, payload["sha256"],
                                      doc=doc, disclosure=True)
                else:
                    return worker_evidence_allowed(
                        db, latest_payload, esr_id, disclosure=not practice_only, state=state,
                    )
                return True
            except SecurityRejection as exc:
                logger.warning("Document security blocked model disclosure (%s).", exc.reason)
                return False

    veteran = (state.get("veteransById") or {}).get(case.get("veteranId")) or {}
    doc = (state.get("evidenceDocumentsById") or {}).get(payload.get("documentId")) or {}
    local_only = not model_case_allowed(state, esr_id) or (doc.get("security") or {}).get("syntheticOnly")
    with execution_scope(
        operation, actor=str(actor_id), role="staff", esr_id=esr_id,
        organization=organization, evidence_version=source_version,
        authorized=still_authorized, lease=lease,
    ), model_privacy_scope(str(actor_id), state):
        if task_name == TASK_NAME and payload.get("summaryOnly"):
            result = None
            if not local_only and external_provider_configured():
                pages = {page["page"]: page["text"] for page in doc["processing"]["allPages"]}
                try:
                    result = retry_ai_summaries_for_document(doc, pages)
                except DocumentProcessingError:
                    pass
            finish_summary_refresh(job_id, lease, result)
        else:
            _run_authorized_job(
                job_id, task_name, lease, payload, original, veteran.get("displayName"),
                local_only=bool(local_only),
            )
    return True


def _run_authorized_job(job_id: str, task_name: str, lease: str, payload: dict, original,
                        claimant_name: str | None = None, *, local_only: bool = False) -> None:
    if task_name == TRIAGE_TASK_NAME:
        finish_triage_job(job_id, lease, payload["esrId"], force=bool(payload.get("force")))
        return
    if task_name == QA_TASK_NAME:
        from app.services.qa_pipeline import finish_qa_audit_job
        finish_qa_audit_job(job_id, lease, payload["reviewId"], force=bool(payload.get("force")))
        return
    try:
        result = process_document(
            original.display_filename,
            original.content,
            expected_claimant=claimant_name,
            local_only=local_only or original.scan_status == ScanStatus.SYNTHETIC,
        )
    except DocumentProcessingError:
        result = {"error": "Document processing could not be completed.", "retryable": True,
                  "reasonCodes": ["OCR_TEXT_EMPTY"]}
    finish_job(job_id, lease, payload["documentId"], result)


INTAKE_COMMANDS = frozenset({
    "recordIntakeReceipt", "reviewIntakeException", "completeDocumentProcessing", "validateIntake", "updateDocumentCategory",
})


def clear_reason(record: dict, reason: str) -> None:
    record["reasonCodes"] = [code for code in record.get("reasonCodes", []) if code != reason]


def finish_reason(state, doc, reason, section_id, now, note):
    """Close only matching findings. Mixed findings retain the remaining reasons."""
    for issue in state["intakeExceptionsById"].values():
        if issue.get("documentId") != doc["id"] or issue["status"] not in {"open", "escalated"}:
            continue
        reasons = exception_reasons(issue)
        if reason not in reasons:
            continue
        if issue["id"] == f"issue-{doc['id']}-processing":
            if reason in quarantine_reasons(doc) or (doc.get("processing") or {}).get("error") or doc.get("aiContentStatus") == "human-review-required":
                continue
        elif section_id and issue.get("sectionId") != section_id and not issue["id"].startswith(f"issue-{doc['id']}-{section_id}-"):
            continue
        remaining = (reasons - {reason}) & quarantine_reasons(doc)
        if remaining:
            touch(issue, now, reasonCodes=sorted(remaining), reasonCode=sorted(remaining)[0],
                  detail="Staff review required: " + ", ".join(sorted(remaining)))
        else:
            touch(issue, now, status="resolved", resolution=note)
    pending = any(i.get("documentId") == doc["id"] and i["status"] in {"open", "escalated"}
                  for i in state["intakeExceptionsById"].values())
    review = pending or bool(quarantine_reasons(doc))
    if doc.get("classificationStatus") in {"queued", "processing"}:
        return
    doc["classificationStatus"] = "needs-human-review" if review else "indexed"
    doc.setdefault("processing", {})["status"] = "needs-review" if review else "indexed"


def apply_intake_command(state: dict, action: str, args: list, actor: str) -> dict:
    if not args or not isinstance(args[0], str):
        raise PublicError(422, "Select an Intake record.")
    now = timestamp()
    object_id = args[0]
    issue = state["intakeExceptionsById"].get(object_id) if action == "reviewIntakeException" else None
    if issue:
        esr_id = issue["esrId"]
    elif action == "updateDocumentCategory":
        doc_key = object_id.split("::")[0]
        doc = state["evidenceDocumentsById"].get(doc_key)
        esr_id = doc["esrId"] if doc else None
    else:
        esr_id = object_id
    esr = state["esrsById"].get(esr_id)
    view = with_intake_views(state)["intake"]["viewsByEsrId"].get(esr_id)
    if not esr or not view:
        raise PublicError(422, "This record is no longer active in Intake.")

    if action == "recordIntakeReceipt":
        if view["receiptReady"]:
            raise PublicError(422, "The receipt and acknowledgement are already recorded.")
        if len(args) > 2 or (len(args) == 2 and args[1] is not None and not isinstance(args[1], str)):
            raise PublicError(422, "Enter a valid receipt reference.")
        reference = (args[1] or "").strip() if len(args) > 1 else ""
        touch(esr, now, intakeStatus="processing", aepRecordedAt=now, receiptStatus="received",
              receiptReference=reference[:150] or f"LOCAL-ESR-{esr_id}")
        event = "intake-aep-recorded"
    elif action == "reviewIntakeException":
        doc = state["evidenceDocumentsById"].get(issue.get("documentId")) if issue else None
        historical_hold = (issue and doc and issue["status"] == "resolved" and len(args) == 3
                           and args[1] in {"excluded", "identity-verified"} and remaining_issue_holds(issue, doc))
        if not issue or (issue["status"] not in {"open", "escalated"} and not historical_hold):
            raise PublicError(422, "This exception has already been dispositioned.")
        if len(args) != 3 or args[1] not in ("resolved", "escalated", "excluded", "identity-verified") or not isinstance(args[2], str) or not args[2].strip():
            raise PublicError(422, "Choose a disposition and enter a review note.")
        
        disposition = args[1]
        note = args[2].strip()[:2000]
        doc_id = issue.get("documentId")
        original_id = issue.get("duplicateOfDocumentId")
        linked = esr.get("evidenceDocumentIds", [])
        if (
            disposition == "resolved"
            and issue.get("kind") == "duplicate-document"
            and doc_id != original_id
            and doc_id in linked
            and original_id in linked
        ):
            raise PublicError(422, "Exclude the duplicate copy to keep the existing file.")

        if doc and (doc.get("esrId") != esr_id or doc_id not in linked):
            raise PublicError(422, "The source is no longer attached to this case.")
        reasons = exception_reasons(issue)
        if disposition == "resolved" and (reasons or (doc and quarantine_reasons(doc) and issue["id"] == f"issue-{doc_id}-processing")):
            raise PublicError(422, "Address the underlying document hold before resolving it.")

        if disposition == "identity-verified":
            if not doc or "CLAIMANT_MISMATCH" not in reasons:
                raise PublicError(422, "Select a claimant identity finding to verify.")
            sections = doc.get("sections") or []
            affected = [s for s in sections if s.get("wrongPatient") or s.get("claimantMatch") == "mismatch"]
            if len(affected) > 1 and not issue.get("sectionId") and issue["id"].endswith("-processing"):
                raise PublicError(422, "Verify each mismatched section individually.")
            section = next((s for s in affected if issue.get("sectionId") == s["sectionId"]
                            or issue["id"].endswith(f"-{s['sectionId']}-mismatch")), None)
            if section is None and len(affected) == 1:
                section = affected[0]
            verification = {"actor": actor, "at": now, "note": note, "sourceHash": doc.get("sourceHash")}
            if section:
                section.update(claimantMatch="aligned", wrongPatient=False, claimantMismatch=False,
                               identityVerification=verification)
                section["issues"] = [v for v in section.get("issues", []) if not v.lower().startswith("claimant mismatch")]
                section["actionRequired"] = bool(section["issues"])
                section["status"] = "needs-human-review" if section["actionRequired"] else "indexed"
            if not any(s.get("wrongPatient") or s.get("claimantMatch") == "mismatch" for s in sections):
                doc.setdefault("quality", {})["claimantMatch"] = "aligned"
                clear_reason(doc["quality"], "CLAIMANT_MISMATCH")
                clear_reason(doc.setdefault("processing", {}), "CLAIMANT_MISMATCH")
                touch(doc, now, identityVerification=verification)
            finish_reason(state, doc, "CLAIMANT_MISMATCH", section["sectionId"] if section else None, now, note)
            object_id, event = doc_id, "intake-exception-resolved"
        elif disposition == "excluded":
            touch(issue, now, status="resolved", resolution=f"Excluded: {note}")
            if doc_id:
                for related in state["intakeExceptionsById"].values():
                    if related.get("documentId") == doc_id and related.get("esrId") == esr_id and related["status"] in {"open", "escalated"}:
                        touch(related, now, status="resolved", resolution=f"Source excluded: {note}")
                if doc_id in esr.get("evidenceDocumentIds", []):
                    esr["evidenceDocumentIds"] = [d for d in esr["evidenceDocumentIds"] if d != doc_id]
                for cid in esr.get("contentionIds", []):
                    contention = state["contentionsById"].get(cid)
                    if contention and doc_id in contention.get("evidenceDocumentIds", []):
                        contention["evidenceDocumentIds"] = [d for d in contention["evidenceDocumentIds"] if d != doc_id]
                doc = state["evidenceDocumentsById"].get(doc_id)
                if doc:
                    touch(doc, now, classificationStatus="excluded", isExcluded=True, isDuplicate=False, duplicateOf=None)
            object_id = doc_id or esr_id
            event = "intake-exception-resolved"
        elif disposition == "resolved":
            touch(issue, now, status="resolved", resolution=note)
            for section in (doc or {}).get("sections", []):
                if issue["id"] == f"issue-{doc_id}-{section.get('sectionId')}-duplicate":
                    section.update(isDuplicate=False, duplicateOf=None)
                    section["issues"] = [v for v in section.get("issues", []) if not v.lower().startswith("possible duplicate")]
                    section["actionRequired"] = bool(section["issues"] or section.get("wrongPatient") or section.get("unreadable") or section.get("lowConfidenceFallback"))
                    section["status"] = "needs-human-review" if section["actionRequired"] else "indexed"
            if doc and issue.get("kind") in {"possible-duplicate", "duplicate-document"}:
                touch(doc, now, isDuplicate=False, duplicateOf=None)
            if doc and not quarantine_reasons(doc) and not any(
                i.get("documentId") == doc_id and i["status"] in {"open", "escalated"}
                for i in state["intakeExceptionsById"].values()
            ):
                touch(doc, now, classificationStatus="indexed")
            object_id = doc_id or esr_id
            event = "intake-exception-resolved"
        else:
            touch(issue, now, status="escalated", resolution=note)
            object_id = doc_id or esr_id
            event = "intake-exception-escalated"
    elif action == "completeDocumentProcessing":
        if not view["canProcessLegacy"]:
            raise PublicError(422, "Uploaded documents are processed by the Intake worker.")
        for key in view["documentIds"]:
            doc = state["evidenceDocumentsById"][key]
            if not doc.get("processing") and doc["classificationStatus"] in {"queued", "processing"}:
                touch(doc, now, classificationStatus="indexed",
                      classifiedPageCount=doc["pageCount"] - doc["unreadablePageCount"])
        if not any(state["evidenceDocumentsById"][key]["classificationStatus"] in {"queued", "processing"}
                   for key in view["documentIds"]):
            touch(esr, now, intakeStatus="requires-attention")
        event = "intake-document-reviewed"
    elif action == "updateDocumentCategory":
        doc_id = args[0]
        section_id = args[2] if len(args) > 2 else None
        if "::" in doc_id:
            doc_id, section_id = doc_id.split("::", 1)
        doc = state["evidenceDocumentsById"].get(doc_id)
        if not doc:
            raise PublicError(404, "Document not found.")
        if len(args) < 2 or not isinstance(args[1], str) or not args[1].strip():
            raise PublicError(422, "Select a valid document category.")
        new_category = args[1].strip()
        if new_category not in EVIDENCE_CATEGORIES and new_category != "hospital":
            raise HTTPException(422, f"Invalid category {new_category}.")

        sections = doc.get("sections", [])
        if doc_id not in esr["evidenceDocumentIds"] or doc.get("isExcluded"):
            raise PublicError(422, "Select an attached document.")
        if not section_id and len(sections) > 1:
            raise PublicError(422, "Confirm the category of an individual logical document.")
        section = next((s for s in sections if s.get("sectionId") == section_id), None) if section_id else next(iter(sections), None)
        if section_id and section is None:
            raise PublicError(404, "Document section not found.")
        if section:
            section.update(category=new_category, userReclassified=True, classificationSource="staff_verified", lowConfidenceFallback=False)
            clear_reason(section, "LOW_CONFIDENCE_FALLBACK")
            section["issues"] = [v for v in section.get("issues", []) if not v.startswith("LOW_CONFIDENCE_FALLBACK")]
            section["actionRequired"] = bool(section["issues"] or section.get("unreadable") or section.get("wrongPatient") or section.get("isDuplicate"))
            section["status"] = "needs-human-review" if section["actionRequired"] else "indexed"
        processing = doc.setdefault("processing", {})
        if len(sections) <= 1:
            doc.update(category=new_category, classificationSource="staff_verified")
            processing["classificationSource"] = "staff_verified"
        if not any(s.get("lowConfidenceFallback") for s in sections):
            processing["lowConfidenceFallback"] = False
            clear_reason(processing, "LOW_CONFIDENCE_FALLBACK")
            clear_reason(doc.setdefault("quality", {}), "LOW_CONFIDENCE_FALLBACK")
        touch(doc, now, userReclassified=True)
        finish_reason(state, doc, "LOW_CONFIDENCE_FALLBACK", section.get("sectionId") if section else None,
                      now, f"Category confirmed as {new_category} by staff.")
        object_id = doc_id
        event = "intake-document-reviewed"
    else:
        if not view["canValidate"]:
            raise HTTPException(422, view["blocker"])
        touch(esr, now, intakeStatus="ready-for-triage",
              triageProcessing={"status": "queued", "queuedAt": now})
        event = "intake-validated"

    from app.services.qa_rules import invalidate_stale_qa_reviews
    from app.services.triage import invalidate_stale_triage_plans
    if event in {"intake-exception-resolved", "intake-document-reviewed"}:
        invalidate_stale_triage_plans(state, esr_id, now, "Linked evidence changed in Intake; re-triage required.")
        invalidate_stale_qa_reviews(
            state,
            esr_id,
            now,
            "Linked evidence updated in Intake; QA re-verification required.",
            affected_doc_ids={object_id} if object_id and str(object_id).startswith("doc-") else None,
        )
    activity(state, esr_id, object_id, event, actor, now)
    refresh_intake_work(state, esr_id, now)
    state.update(revision=state["revision"] + 1, updatedAt=now)
    return {"state": state, "value": {}}
