import hashlib
import logging
import re
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.agents.intake.parser import (
    import_exam_request,
    parse_exam_request,
    read_bundled_request,
    scenario_files,
)
from app.core.config import settings
from app.security.audit.capture import capture, prepared
from app.core.database import get_db, retry_database_transaction
from app.core.security import CurrentUser, get_current_user
from app.core.security import has_permission
from app.models import (CaseAccessGrant, CaseOrganization, Organization, OutboxJob,
                        StaffOrganizationMembership)
from app.security.authorization import (
    authorized_esr_ids,
    project_workspace,
    require_case_access,
    revalidate_staff_access,
)
from app.security.ai.runtime import external_provider_configured, require_publication
from app.security.documents.access import evidence_context_version, model_evidence_scope, verify_staff_evidence
from app.security.documents.budget import document_budget, remaining_seconds
from app.security.documents.policy import POLICY_VERSION, parse_xml
from app.security.documents.binary import inspect_binary
from app.security.documents.scanner import ScanStatus
from app.security.documents.storage import (
    InspectedDocument,
    inspect_original,
    old_job_contents,
    store_original,
    verified_original,
)
from app.security.documents.uploads import intake_uploads
from app.security.errors import PublicError, SecurityRejection
from app.security.privacy import PrivateJSONResponse, redact_text
from app.security.privacy_model import model_case_allowed
from app.security.request_context import request_id
from app.services.intake_store import TASK_NAME, add_case, queue_document, record, save_state, timestamp, touch
from app.services.intake_view import with_intake_views
from app.services.scheduling import normalize_state_code
from app.services.stage_ai import generate_stage_review, local_intake_review, select_work, stage_sources
from app.services.triage import with_triage_view
from app.services.workspace_store import get_state, save_next_state

router = APIRouter(prefix="/intake", tags=["Intake"], default_response_class=PrivateJSONResponse)
logger = logging.getLogger(__name__)
IntakeFile = Annotated[UploadFile, File()]


class DocumentReviewDecision(BaseModel):
    reviewId: str
    decision: Literal["accepted-for-human-review", "rejected"]


def intake_actor(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if settings.app_env != "dev":
        raise PublicError(404, "Intake actions are unavailable in this workspace.")
    if user.role != "staff" or not has_permission(user, "intake:receive"):
        raise PublicError(403, "This role cannot manage Intake records.")
    return user


def intake_case(db: Session, user: CurrentUser, esr_id: str, state: dict | None = None) -> None:
    require_case_access(db, user, esr_id, state if state is not None else get_state(db, initialize=False))


def intake_state_view(db: Session, user: CurrentUser, state: dict) -> dict:
    return with_triage_view(with_intake_views(project_workspace(db, user, state)))


def grant_creator_case_access(db: Session, user: CurrentUser, esr_id: str) -> None:
    """A case creator receives one explicit assignment; this grants no other ESRs."""
    if user.role != "staff" or not has_permission(user, "case:create"):
        raise PublicError(403, "Case creation is not permitted for this account.")
    org_id = "local-development"
    if db.get(Organization, org_id) is None:
        db.add(Organization(organization_id=org_id, name="Local Development Workspace"))
        db.flush()
    membership = db.scalar(select(StaffOrganizationMembership).where(
        StaffOrganizationMembership.account_id == user.user_id,
        StaffOrganizationMembership.organization_id == org_id,
    ))
    if membership is None:
        db.add(StaffOrganizationMembership(account_id=user.user_id, organization_id=org_id))
    elif not membership.active:
        membership.active = True
    if db.get(CaseOrganization, esr_id) is None:
        db.add(CaseOrganization(esr_id=esr_id, organization_id=org_id, assigned_by=user.user_id))
        db.flush()
    grant = db.scalar(select(CaseAccessGrant).where(
        CaseAccessGrant.account_id == user.user_id,
        CaseAccessGrant.esr_id == esr_id,
    ))
    if grant is None:
        db.add(CaseAccessGrant(account_id=user.user_id, esr_id=esr_id,
                               organization_id=org_id, granted_by=user.user_id))
    elif not grant.active:
        grant.active = True
    db.flush()


def _save_intake_snapshot(db: Session, state: dict, now: str) -> None:
    from app.services.workspace_store import get_snapshot
    snapshot = get_snapshot(db)
    revision = snapshot.revision if snapshot else state.get("revision", 0)
    state.update(revision=revision + 1, updatedAt=now)
    save_next_state(db, revision, state)
    db.commit()


@router.post("/esrs/{esr_id}/document-review")
def review_documents(esr_id: str, _user: CurrentUser = Depends(intake_actor),
                     db: Session = Depends(get_db)) -> dict:
    state = get_state(db, initialize=False)
    if not has_permission(_user, "document:review"):
        raise PublicError(403, "Document review is not permitted for this account.")
    intake_case(db, _user, esr_id, state)
    if not has_permission(_user, "ai:review"):
        raise PublicError(403, "AI review is not permitted for this account.")
    if not settings.ai_enabled:
        raise PublicError(503, "Document review is not enabled for this workspace.")

    verify_staff_evidence(db, _user, state, esr_id)
    scoped = project_workspace(db, _user, state, only_esr=esr_id)
    work = select_work(scoped, "Intake", esr_id)
    evidence_version = evidence_context_version(state, esr_id)
    key = f"document-review-{esr_id}"
    previous_review = state["aiInsightsById"].get(key)
    bind = db.get_bind()
    use_model = (external_provider_configured()
                 and model_case_allowed(state, esr_id)
                 and has_permission(_user, "privacy:model:disclose"))
    if use_model:
        try:
            verify_staff_evidence(db, _user, state, esr_id, disclosure=True)
        except SecurityRejection as exc:
            # Locally eligible fixture evidence may lack a disclosable original.
            if exc.reason not in {"document_unapproved", "document_original_missing"}:
                raise
            use_model = False
    db.close()
    if use_model:
        sources = stage_sources(scoped, work)
        with model_evidence_scope(db, _user, state, esr_id, "intake.review_documents") as execution:
            review = generate_stage_review(scoped, "Intake", esr_id, document_checklist=True)
    else:
        review = local_intake_review(scoped, work)
    now = timestamp()
    item = {**record(key, now), "esrId": esr_id, "entityId": esr_id, "stage": "Intake",
            "title": "Document review assistant", "explanation": review["overview"]["text"],
            "rules": [], "evidenceDocumentIds": [], "provenance": (
                "deterministic-rules" if review.get("mode") == "deterministic-only" else "ai-review"
            ),
            "evidenceVersion": evidence_version,
            "decision": "pending", "documentReview": {**review, "reviewId": str(uuid4()), "format": "checklist"}}

    def publish_review() -> dict:
        with Session(bind, autoflush=False, expire_on_commit=False) as writer:
            if writer.get_bind().dialect.name == "sqlite":
                # Reserve the write transaction before reading the snapshot.
                writer.execute(text("BEGIN IMMEDIATE"))
            latest = get_state(writer, initialize=False)
            revalidate_staff_access(writer, _user, latest, {esr_id})
            if use_model:
                require_publication(execution)
            verify_staff_evidence(writer, _user, latest, esr_id, disclosure=use_model)
            evidence_changed = evidence_version != evidence_context_version(latest, esr_id)
            review_changed = previous_review != latest["aiInsightsById"].get(key)
            if evidence_changed or review_changed:
                raise PublicError(409, "The Intake records changed during this review. Run the review again.")
            if use_model:
                current = project_workspace(writer, _user, latest, only_esr=esr_id)
                if sources != stage_sources(current, select_work(current, "Intake", esr_id)):
                    raise PublicError(409, "The Intake records changed during this review. Run the review again.")
            latest["aiInsightsById"][key] = item
            capture(writer, _user, "document.changed", "review_prepared", esr=esr_id, resource=key)
            _save_intake_snapshot(writer, latest, now)
            return latest

    try:
        published = retry_database_transaction(publish_review)
    except DBAPIError as exc:
        logger.warning(
            "Intake document review write failed: request_id=%s error=%s database_code=%s",
            request_id.get(), type(exc).__name__,
            getattr(exc.orig, "sqlite_errorname", None) or getattr(exc.orig, "sqlstate", None),
        )
        raise
    return {"state": intake_state_view(db, _user, published)}


@router.put("/esrs/{esr_id}/document-review/decision")
def decide_document_review(esr_id: str, body: DocumentReviewDecision,
                           user: CurrentUser = Depends(intake_actor), db: Session = Depends(get_db)) -> dict:
    if not has_permission(user, "document:review"):
        raise PublicError(403, "Document review is not permitted for this account.")
    state = get_state(db)
    intake_case(db, user, esr_id, state)
    select_work(state, "Intake", esr_id)
    item = state["aiInsightsById"].get(f"document-review-{esr_id}")
    if not item or item.get("documentReview", {}).get("reviewId") != body.reviewId:
        raise PublicError(409, "This review has been replaced. Open the current review to record a decision.")
    if item.get("evidenceVersion") != evidence_context_version(state, esr_id):
        raise PublicError(409, "The evidence changed. Run a new document review before deciding.")
    verify_staff_evidence(db, user, state, esr_id)
    revalidate_staff_access(db, user, state, {esr_id})
    if item["decision"] != body.decision:
        now = timestamp()
        touch(item, now, decision=body.decision, decidedBy=user.user_id, decidedAt=now)
        key = f"activity-{uuid4()}"
        summary = "AI document review accepted for staff review." if body.decision == "accepted-for-human-review" else "AI document review rejected."
        state["activitiesById"][key] = {
            "id": key, "esrId": esr_id, "entityId": esr_id, "at": now, "actorId": user.user_id,
            "action": "assistance-disposition-recorded", "entityType": "esr", "rationale": summary,
        }
        capture(db, user, "document.changed", "human_review_disposition", esr=esr_id,
                resource=key, resulting_state=body.decision)
        _save_intake_snapshot(db, state, now)
    return {"state": intake_state_view(db, user, state)}


def open_case(state: dict, esr_id: str) -> dict:
    esr = state["esrsById"].get(esr_id)
    if not esr:
        raise PublicError(404, "ESR not found.")
    if esr.get("workflowClosedAt") or esr["intakeStatus"] in {"ready-for-triage", "completed"}:
        raise PublicError(409, "This ESR has already left Intake.")
    if not esr.get("aepRecordedAt"):
        raise PublicError(409, "Record the acknowledgement before uploading files.")
    return esr


def _parse_optional_travel_miles(raw: object) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 1 <= raw <= 5000 else None
    text = str(raw).strip()
    if not text:
        return None
    m = re.match(r"^(\d{1,4})(?:\s*(?:mi|miles?))?$", text, re.IGNORECASE)
    if not m:
        return None
    val = int(m.group(1))
    return val if 1 <= val <= 5000 else None


def _extract_location_and_travel_from_text(combined_text: str) -> tuple[str, str, str, int | None]:
    """Extract Veteran city, stateCode, postalCode, and travelLimitMiles when explicitly present; never fabricate defaults."""
    placeholders = {"city", "state", "zip", "zip code", "postal code", "field", "blank", "not", "n/a", "none", "unknown"}
    city = ""
    state_code = ""
    postal_code = ""

    m_full_addr = re.search(
        r"(?:Address|Location)\s*:\s*([A-Za-z][A-Za-z\s.'-]{1,60}),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)\b",
        combined_text,
    )
    if m_full_addr:
        c_val = m_full_addr.group(1).strip()
        if c_val.casefold() not in placeholders:
            city = c_val[:80]
            state_code = m_full_addr.group(2).upper()
            postal_code = m_full_addr.group(3)

    if not city:
        m_city = re.search(r"(?:Claimant[ \t]+|Veteran[ \t]+)?City[ \t]*:[ \t]*([A-Za-z][A-Za-z .'-]{1,60}?)(?:[ \t]*\||[ \t]*,|[ \t]*\r?\n|$)", combined_text, re.IGNORECASE)
        if m_city:
            c_val = m_city.group(1).strip()
            if c_val.casefold() not in placeholders and not any(c_val.lower().startswith(b) for b in ("state", "zip", "not", "blank")):
                city = c_val[:80]

    if not state_code:
        m_state = re.search(r"(?:Claimant[ \t]+|Veteran[ \t]+)?State(?:[ \t]*Code)?[ \t]*:[ \t]*([A-Za-z]{2})\b", combined_text, re.IGNORECASE)
        if m_state:
            s_val = m_state.group(1).strip().upper()
            if s_val.casefold() not in placeholders:
                state_code = s_val

    if not postal_code:
        m_zip = re.search(r"(?:ZIP(?:[ \t]*Code)?|Postal[ \t]*Code)[ \t]*:[ \t]*(\d{5}(?:-\d{4})?)\b", combined_text, re.IGNORECASE)
        if m_zip:
            postal_code = m_zip.group(1)

    travel_limit_miles = None
    m_travel = re.search(
        r"(?:Travel[ \t]*(?:limit|distance|radius)|Max[ \t]*travel(?:[ \t]*distance)?)[ \t]*[:\-][ \t]*(\d{1,4})[ \t]*(?:mi|miles?)?\b",
        combined_text,
        re.IGNORECASE,
    )
    if m_travel:
        travel_limit_miles = _parse_optional_travel_miles(m_travel.group(1))

    return city, state_code, postal_code, travel_limit_miles


def is_order_xml(filename: str, content: bytes) -> bool:
    if not filename.lower().endswith(".xml"):
        return False
    root = parse_xml(content, intake=True)
    return root.tag.rsplit("}", 1)[-1] in {"ExamSchedulingRequest", "ExamManagementEventNotification"}


def matching_case_document(state, visible_esrs, case_id, extracted):
    """Only compare against the inventory of a selected, accessible claimant case."""
    if not case_id or case_id not in visible_esrs:
        return None
    hashes = {hashlib.sha256(content).hexdigest() for _, content in extracted}
    documents = state["evidenceDocumentsById"]
    for key in state["esrsById"][case_id].get("evidenceDocumentIds", []):
        doc = documents.get(key, {})
        if doc.get("esrId") == case_id and doc.get("sourceHash") in hashes:
            return doc
    return None


def extract_metadata_from_extracted_files(extracted: list[tuple[str, bytes]]) -> dict:
    """Extract claimant name, ESR reference, location, travel limit, contentions, DBQs, branch, and instructions from uploaded files."""
    # Detect if payload contains synthetic/simulated markers
    is_simulated_payload = any(
        any(m in fn.lower() for m in ("synthetic", "mde-ng", "mock", "case_"))
        for fn, _ in extracted
    )

    # 1. First check for XML
    xml_items = [(fn, ct) for fn, ct in extracted if is_order_xml(fn, ct)]
    if len(xml_items) > 1:
        raise PublicError(422, "Choose one exam request XML per case. Attach additional XML documents separately.")
    xml_item = next(iter(xml_items), None)
    if xml_item:
        parsed = parse_exam_request(xml_item[1])
        xml_lower = xml_item[1].lower()
        is_sim_xml = (
            is_simulated_payload
            or "syn" in (parsed.reference or "").lower()
            or "test" in (parsed.reference or "").lower()
            or "example" in (parsed.claimant or "").lower()
            or b'synthetic="true"' in xml_lower
            or b'source="simulation"' in xml_lower
            or b'notvalidatedagainstvaiepd' in xml_lower
        )
        return {
            "claimantName": parsed.claimant or "",
            "esrReference": parsed.reference or "",
            "serviceBranch": parsed.service_group or "",
            "benefitProgram": parsed.program or "Compensation & Pension (C&P Live)",
            "city": parsed.city or "",
            "stateCode": parsed.state_code or "",
            "postalCode": parsed.postal_code or "",
            "travelLimitMiles": parsed.travel_limit_miles,
            "contentions": [{"title": c.title, "classification": c.classification or "Direct Service Connection", "forms": list(c.requested_forms)} for c in parsed.contentions],
            "specialInstructions": parsed.special_instructions or "",
            "fileType": f"Folder / Package ({len(extracted)} files including XML)",
            "examManagementRequest": True,
            "isSimulated": is_sim_xml,
        }

    # 2. Extract text from up to the first 6 PDFs or text files
    all_text_blocks = []
    total_pages = 0
    instructions_found = ""

    for fn, ct in extracted:
        lower_fn = fn.lower()
        if lower_fn.endswith(".pdf"):
            preview = inspect_binary(
                ".pdf", ct, action="preview" if len(all_text_blocks) < 6 else "inspect",
                display_name=fn, intake=True,
            )
            total_pages += preview["pageCount"]
            if "text" in preview:
                pdf_text = preview["text"]
                all_text_blocks.append((fn, pdf_text))
                if "instruction" in lower_fn or "va special examination instructions" in pdf_text.lower():
                    instructions_found = pdf_text
        elif lower_fn.endswith((".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp")):
            ext = "." + lower_fn.rsplit(".", 1)[-1]
            preview = inspect_binary(
                ext, ct, action="extract-intake" if len(all_text_blocks) < 6 else "inspect",
                display_name=fn, intake=True,
            )
            total_pages += preview["pageCount"]
            pages_map = preview.get("pages") or {}
            img_text = "\n".join(str(v) for v in pages_map.values() if v).strip()
            if img_text:
                all_text_blocks.append((fn, img_text))
                if "instruction" in lower_fn or "va special examination instructions" in img_text.lower():
                    instructions_found = img_text
        elif lower_fn.endswith(".txt"):
            try:
                txt = ct.decode("utf-8", errors="ignore")
                all_text_blocks.append((fn, txt))
                total_pages += 1
            except Exception:
                total_pages += 1
        else:
            total_pages += 1

    combined_text = "\n\n".join(f"[{fn}]\n{txt}" for fn, txt in all_text_blocks)

    if any(m in combined_text.lower() for m in ("synthetic", "mde-ng / synthetic", "not an official record", "fictional data")):
        is_simulated_payload = True

    # Claimant extraction
    claimant = ""
    m_claimant = re.search(r'(?:Claimant|Patient|Veteran)(?:\s*Name)?\s*:\s*([A-Za-z\s,.-]+?)(?:\s*\||\s*\n|ID:|SSN:|$)', combined_text, re.IGNORECASE)
    if m_claimant:
        c = m_claimant.group(1).strip()
        if len(c) > 1 and not any(c.lower().startswith(b) for b in ('field', 'not', 'blank', 'example record', 'unfilled')):
            claimant = c

    # ESR Reference extraction
    ref = ""
    m_ref = re.search(r'(?:Request reference|ESR(?:\s*ID|\s*Reference)?|ExaminationId)\s*[:\s]*([A-Za-z0-9\-_]+)', combined_text, re.IGNORECASE)
    if m_ref:
        r = m_ref.group(1).strip()
        if r.lower() not in ('intake', 'cover', 'page', 'not', 'blank'):
            ref = r

    # Service branch extraction (dynamic from document, do not default to Armed Forces)
    branch = ""
    m_branch = re.search(r'(?:Branch|Service branch)\s*[:\s]*([A-Za-z\s]+)', combined_text, re.IGNORECASE)
    if m_branch:
        b = m_branch.group(1).strip()
        for branch_name in ("Navy", "Army", "Air Force", "Coast Guard", "Marine Corps", "Space Force", "Armed Forces"):
            if branch_name.lower() in b.lower():
                branch = branch_name
                break
    elif "coast guard" in combined_text.lower():
        branch = "Coast Guard"
    elif "marine corps" in combined_text.lower():
        branch = "Marine Corps"
    elif "air force" in combined_text.lower():
        branch = "Air Force"
    elif "navy" in combined_text.lower():
        branch = "Navy"
    elif "army" in combined_text.lower():
        branch = "Army"

    # Special instructions extraction - dynamic, preserve full text, no hardcoded fallbacks
    instructions = ""
    if instructions_found:
        m_inst = re.search(r'(Contention\s*01[\s\S]+?)(?=(?:Synthetic example|MDE-NG\s*/\s*SYNTHETIC|\Z))', instructions_found, re.IGNORECASE)
        if m_inst:
            instructions = m_inst.group(1).strip()
        else:
            m_inst2 = re.search(r'(?:VA special examination instructions|Special examination instructions)[\s\S]+?(?=(?:Synthetic example|MDE-NG\s*/\s*SYNTHETIC|\Z))', instructions_found, re.IGNORECASE)
            if m_inst2:
                instructions = m_inst2.group(0).strip()

    if not instructions:
        m_inst_gen = re.search(r'(?:Medical opinion request|Special Instructions?|VA Instructions?)\s*[:\n]\s*([\s\S]+?)(?:\n\n[A-Z][a-z]+ [a-z]+:|\nScheduling|\nEvidence|\nScope|\Z)', combined_text, re.IGNORECASE)
        if m_inst_gen:
            instructions = m_inst_gen.group(1).strip()

    city, state_code, postal_code, travel_limit_miles = _extract_location_and_travel_from_text(combined_text)

    return {
        "claimantName": claimant,
        "esrReference": ref,
        "serviceBranch": branch,
        "benefitProgram": "Compensation & Pension (C&P Live)",
        "city": city,
        "stateCode": state_code,
        "postalCode": postal_code,
        "travelLimitMiles": travel_limit_miles,
        "contentions": [],
        "specialInstructions": instructions,
        "fileType": f"Medical Folder ({len(extracted)} files)" if len(extracted) > 1 else extracted[0][0],
        "total_pages": total_pages,
        "isSimulated": is_simulated_payload,
    }


@router.post("/esrs/inspect")
@document_budget(intake=True)
def inspect_esr(
    file: UploadFile = File(None),
    files: list[UploadFile] = File(None),
    scenario_id: Annotated[str | None, Form()] = None,
    name: Annotated[str | None, Form()] = None,
    contentions: Annotated[str | None, Form()] = None,
    synthetic: Annotated[bool, Form()] = True,
    _user: CurrentUser = Depends(intake_actor),
    db: Session = Depends(get_db),
) -> dict:
    # 1. Bundled scenario inspection
    if scenario_id:
        scenario = scenario_files().get(scenario_id)
        if not scenario:
            raise PublicError(404, "This example request is unavailable.")
        _, path = scenario
        loaded = read_bundled_request(path)
        if not loaded:
            raise PublicError(503, "This example request could not be read.")
        parsed, content = loaded
        state = get_state(db, initialize=False)
        visible_esrs = authorized_esr_ids(db, _user, state)
        existing = next((esr for esr in state["esrsById"].values()
                         if esr.get("id") in visible_esrs
                         and esr.get("examManagement", {}).get("esrId") == parsed.reference), None)
        capture(db, _user, "document.inspected", "intake_example_preview",
                esr=existing["id"] if existing else None)
        db.commit()
        return {
            "claimantName": parsed.claimant or "",
            "esrReference": parsed.reference,
            "serviceBranch": parsed.service_group or "",
            "benefitProgram": parsed.program or "Compensation & Pension (C&P Live)",
            "city": parsed.city or "",
            "stateCode": parsed.state_code or "",
            "postalCode": parsed.postal_code or "",
            "travelLimitMiles": parsed.travel_limit_miles,
            "contentions": [{"title": c.title, "classification": c.classification, "forms": list(c.requested_forms)} for c in parsed.contentions],
            "specialInstructions": parsed.special_instructions or "",
            "fileType": "XML (EMS Examination Request)",
            "fileSize": len(content),
            "fileCount": 1,
            "pageCount": 1,
            "isDuplicate": bool(existing),
            "existingEsrId": existing["id"] if existing else None,
            "duplicateReason": f"An active ESR with Reference '{parsed.reference}' is already in Intake (Case ID: {existing['id']})." if existing else None,
            "isSimulated": "syn" in (parsed.reference or "").lower() or "example" in (parsed.claimant or "").lower(),
        }

    # 2. Uploaded files inspection (handles folder archive or multiple files)
    extracted = [(doc.filename, doc.content) for doc in intake_uploads(file, files, synthetic=synthetic)]
    if not extracted:
        raise PublicError(422, "Select at least one document, folder, or choose a bundled request.")

    total_size = sum(len(ct) for _, ct in extracted)
    metadata = extract_metadata_from_extracted_files(extracted)
    remaining_seconds(60)

    claimant_display = (name.strip() if name and name.strip() else metadata["claimantName"])
    if not metadata.get("examManagementRequest") and contentions and contentions.strip():
        titles = [t.strip() for t in contentions.splitlines() if t.strip()]
        metadata["contentions"] = [{"title": t, "classification": "Direct Service Connection", "forms": []} for t in titles]

    # File inspection can outlast a worker update. Start the database-only
    # duplicate check and audit together after inspecting the uploads.
    bind = db.get_bind()
    db.close()

    def finish_preview() -> dict:
        with Session(bind, autoflush=False, expire_on_commit=False) as writer:
            if bind.dialect.name == "sqlite":
                writer.execute(text("BEGIN IMMEDIATE"))
            return _uploaded_preview(writer, _user, extracted, metadata, claimant_display, total_size, synthetic)

    return retry_database_transaction(finish_preview)


def _uploaded_preview(db, _user, extracted, metadata, claimant_display, total_size, synthetic) -> dict:
    state = get_state(db, initialize=False)
    visible_esrs = authorized_esr_ids(db, _user, state)
    existing_claimant_esr = None
    if claimant_display:
        for esr in state.get("esrsById", {}).values():
            if esr.get("id") not in visible_esrs:
                continue
            vet = state.get("veteransById", {}).get(esr.get("veteranId"), {})
            if vet.get("displayName", "").casefold() == claimant_display.casefold():
                existing_claimant_esr = esr["id"]
                break

    order_case = next((key for key in visible_esrs if metadata.get("examManagementRequest")
                       and state["esrsById"][key].get("examManagement", {}).get("esrId") == metadata["esrReference"]), None)
    dup_doc = matching_case_document(state, visible_esrs, order_case, extracted)
    is_dup = bool(dup_doc) or bool(existing_claimant_esr)
    dup_reason = (f"File '{dup_doc.get('title')}' was already uploaded in Case '{dup_doc.get('esrId')}'." if dup_doc
                  else f"An active intake case '{existing_claimant_esr}' already exists for claimant '{claimant_display}'." if existing_claimant_esr else None)

    capture(db, _user, "document.inspected", "intake_upload_preview", count=len(extracted))
    db.commit()
    return {
        "claimantName": claimant_display,
        "esrReference": metadata["esrReference"],
        "serviceBranch": metadata["serviceBranch"],
        "benefitProgram": metadata["benefitProgram"],
        "city": metadata.get("city", ""),
        "stateCode": metadata.get("stateCode", ""),
        "postalCode": metadata.get("postalCode", ""),
        "travelLimitMiles": metadata.get("travelLimitMiles"),
        "contentions": metadata["contentions"],
        "specialInstructions": metadata["specialInstructions"],
        "fileType": metadata["fileType"],
        "examManagementRequest": metadata.get("examManagementRequest", False),
        "fileSize": total_size,
        "fileCount": len(extracted),
        "pageCount": metadata.get("total_pages") or len(extracted),
        "isDuplicate": is_dup,
        "existingEsrId": dup_doc.get("esrId") if dup_doc else existing_claimant_esr,
        "duplicateReason": dup_reason,
        "isSimulated": metadata.get("isSimulated", synthetic),
    }


@router.post("/esrs", status_code=202)
@document_budget(intake=True)
def create_esr(
    file: UploadFile = File(None),
    files: list[UploadFile] = File(None),
    name: Annotated[str | None, Form()] = None,
    contentions: Annotated[str | None, Form()] = None,
    special_instructions: Annotated[str | None, Form()] = None,
    service_branch: Annotated[str | None, Form()] = None,
    esr_reference: Annotated[str | None, Form()] = None,
    city: Annotated[str | None, Form()] = None,
    state_code: Annotated[str | None, Form()] = None,
    postal_code: Annotated[str | None, Form()] = None,
    travel_limit_miles: Annotated[int | None, Form()] = None,
    synthetic: Annotated[bool, Form()] = True,
    user: CurrentUser = Depends(intake_actor),
    db: Session = Depends(get_db),
) -> dict:
    if not has_permission(user, "case:create"):
        raise PublicError(403, "Case creation is not permitted for this account.")
    if not has_permission(user, "document:upload"):
        raise PublicError(403, "Document upload is not permitted for this account.")
    uploads = intake_uploads(file, files, synthetic=synthetic)
    extracted = [(doc.filename, doc.content) for doc in uploads]
    if not extracted:
        raise PublicError(422, "Select at least one document or medical folder.")

    metadata = extract_metadata_from_extracted_files(extracted)

    if metadata.get("examManagementRequest"):
        order = next(doc for doc in uploads if is_order_xml(doc.filename, doc.content))
        received = receive_exam_management(
            db, user, order, attachments=tuple(doc for doc in uploads if doc is not order),
            city=(city or "").strip(), state_code=normalize_state_code(state_code),
            postal_code=(postal_code or "").strip(),
        )
        return {**received, "documentId": received["state"]["esrsById"][received["esrId"]]["evidenceDocumentIds"][0]}

    claimant_name = (name or "").strip() or metadata["claimantName"]
    remaining_seconds(60)
    titles = [t.strip() for t in (contentions or "").splitlines() if t.strip()]
    if not titles:
        raise PublicError(422, "Enter a manual examination order or upload the governing ESR XML.")

    instructions = (special_instructions or "").strip() or metadata["specialInstructions"]
    branch = (service_branch or "").strip() or metadata["serviceBranch"]
    ref = (esr_reference or "").strip() or metadata["esrReference"]
    resolved_city = (city or "").strip() or metadata.get("city", "")
    resolved_state = normalize_state_code((state_code or "").strip() or metadata.get("stateCode", ""))
    resolved_postal = (postal_code or "").strip() or metadata.get("postalCode", "")
    resolved_travel_limit = _parse_optional_travel_miles(travel_limit_miles)
    if resolved_travel_limit is None:
        resolved_travel_limit = metadata.get("travelLimitMiles")
    is_sim = metadata.get("isSimulated", synthetic)

    state = get_state(db)
    now = timestamp()

    # A new order has no case inventory unless staff supply an existing reference.
    if len(extracted) == 1 and esr_reference and claimant_name:
        visible = authorized_esr_ids(db, user, state)
        for key in visible:
            case = state["esrsById"][key]
            holder = state["veteransById"].get(case.get("veteranId"), {})
            if (case.get("sourceReference") == esr_reference.strip()
                    and holder.get("displayName", "").casefold() == claimant_name.casefold()
                    and matching_case_document(state, visible, key, extracted)):
                raise PublicError(409, "This document already exists on this case.")
    esr = add_case(state, claimant_name, titles, user.user_id, now, is_simulated=is_sim)
    esr["orderSource"] = "staff_entered"
    esr["orderEnteredBy"] = user.user_id
    esr["specialInstructions"] = instructions
    esr["isSimulated"] = is_sim
    if ref:
        esr["sourceReference"] = ref
    if resolved_postal:
        esr["postalCode"] = resolved_postal
    if resolved_travel_limit is not None:
        esr["travelLimitMiles"] = resolved_travel_limit

    vet = state["veteransById"].get(esr["veteranId"])
    if vet:
        if branch:
            vet["serviceGroup"] = branch
        if ref:
            vet["claimIdentifier"] = ref
        if resolved_city:
            vet["city"] = resolved_city
        if resolved_state:
            vet["stateCode"] = resolved_state
        if resolved_postal:
            vet["postalCode"] = resolved_postal
        if resolved_travel_limit is not None:
            vet["travelLimitMiles"] = resolved_travel_limit

    # Queue ALL files from the folder/batch into the new ESR
    doc_ids = []
    grant_creator_case_access(db, user, esr["id"])
    for doc in uploads:
        doc_id = queue_document(db, state, esr, doc.filename, doc.content, now,
                                actor_id=user.user_id, inspection=doc)
        doc_ids.append(doc_id)

    next_state = save_state(db, state, esr["id"])
    capture(db, user, "document.changed", "intake_received", esr=esr["id"], count=len(doc_ids))
    db.commit()
    return {"esrId": esr["id"], "documentId": doc_ids[0] if doc_ids else None, "documentIds": doc_ids, "state": intake_state_view(db, user, next_state)}


@router.get("/exam-management/examples")
def exam_management_examples(_user: CurrentUser = Depends(intake_actor)) -> dict:
    return {"items": [{"id": key, "title": title} for key, (title, _) in scenario_files().items()]}


def receive_exam_management(
    db: Session, user: CurrentUser, document: InspectedDocument, *,
    bundled: bool = False, attachments: tuple[InspectedDocument, ...] = (),
    city: str = "", state_code: str = "", postal_code: str = "",
) -> dict:
    if not has_permission(user, "case:create") or not has_permission(user, "document:upload"):
        raise PublicError(403, "Case creation is not permitted for this account.")
    parsed = parse_exam_request(document.content)
    state = get_state(db)
    visible = authorized_esr_ids(db, user, state)
    existing = next((state["esrsById"][key] for key in visible
                     if state["esrsById"][key].get("examManagement", {}).get("esrId") == parsed.reference), None)
    if existing and not bundled:
        raise PublicError(409, "This ESR already exists in Intake.")
    esr, created = (existing, False) if existing else import_exam_request(
        state, parsed, document.content, document.filename, user.user_id, existing_ids=visible,
    )
    doc_ids = []
    if created:
        grant_creator_case_access(db, user, esr["id"])
        document_id = esr["evidenceDocumentIds"][0]
        state["evidenceDocumentsById"][document_id]["security"] = store_original(
            db, document, document_id, esr["id"], user.user_id,
        )
        vet = state["veteransById"][esr["veteranId"]]
        if city and not parsed.city:
            vet["city"] = city
        if state_code and not parsed.state_code:
            vet["stateCode"] = state_code
        if postal_code and not parsed.postal_code:
            vet["postalCode"] = esr["postalCode"] = postal_code
        now = timestamp()
        for item in attachments:
            doc_ids.append(queue_document(db, state, esr, item.filename, item.content, now,
                                          actor_id=user.user_id, inspection=item))
        capture(db, user, "document.changed", "exam_management_received",
                esr=esr["id"], count=len(doc_ids))
        _save_intake_snapshot(db, state, now)
    else:
        intake_case(db, user, esr["id"], state)
    return {"esrId": esr["id"], "created": created, "documentIds": doc_ids,
            "state": intake_state_view(db, user, state)}


@router.post("/exam-management/examples/{scenario_id}", status_code=202)
def receive_exam_management_example(scenario_id: str, user: CurrentUser = Depends(intake_actor),
                                    db: Session = Depends(get_db)) -> dict:
    scenario = scenario_files().get(scenario_id)
    if not scenario:
        raise PublicError(404, "This example request is unavailable.")
    _, path = scenario
    loaded = read_bundled_request(path)
    if not loaded:
        raise PublicError(503, "This example request could not be read.")
    parsed, content = loaded
    state = get_state(db)
    visible = authorized_esr_ids(db, user, state)
    existing = next((state["esrsById"][key] for key in visible
                     if state["esrsById"][key].get("examManagement", {}).get("esrId") == parsed.reference), None)
    if existing:
        raise PublicError(409, "This ESR scenario is already active in Intake. Duplicate entry was blocked.")
    document = inspect_original(path.name, content, synthetic=True, allowed=frozenset({".xml"}))
    return receive_exam_management(db, user, document, bundled=True)


@router.post("/exam-management/esrs", status_code=202)
def receive_exam_management_upload(
    file: UploadFile = File(None),
    files: list[UploadFile] = File(None),
    city: Annotated[str | None, Form()] = None,
    state_code: Annotated[str | None, Form()] = None,
    postal_code: Annotated[str | None, Form()] = None,
    synthetic: Annotated[bool, Form()] = True,
    user: CurrentUser = Depends(intake_actor),
    db: Session = Depends(get_db),
) -> dict:
    if not has_permission(user, "case:create") or not has_permission(user, "document:upload"):
        raise PublicError(403, "Case creation is not permitted for this account.")
    if not synthetic:
        raise PublicError(422, "Confirm that the document contains no real claimant records.")
    uploads = intake_uploads(file, files, synthetic=synthetic)
    if not uploads:
        raise PublicError(422, "Choose an Exam Management XML file or medical folder.")

    xml_docs = [doc for doc in uploads if is_order_xml(doc.filename, doc.content)]
    if len(xml_docs) != 1:
        raise PublicError(422, "Choose exactly one Exam Management XML file.")
    return receive_exam_management(
        db, user, xml_docs[0], attachments=tuple(doc for doc in uploads if doc is not xml_docs[0]),
        city=(city or "").strip(), state_code=normalize_state_code(state_code),
        postal_code=(postal_code or "").strip(),
    )


@router.post("/esrs/{esr_id}/documents", status_code=202)
def attach_document(esr_id: str,
                    file: UploadFile = File(None),
                    files: list[UploadFile] = File(None),
                    synthetic: Annotated[bool, Form()] = True,
                    _user: CurrentUser = Depends(intake_actor), db: Session = Depends(get_db)) -> dict:
    if not has_permission(_user, "document:upload"):
        raise PublicError(403, "Document upload is not permitted for this account.")
    state = get_state(db)
    intake_case(db, _user, esr_id, state)
    if not synthetic:
        raise PublicError(422, "Confirm that the document contains no real claimant records.")
    uploads = intake_uploads(file, files, synthetic=synthetic)
    if not uploads:
        raise PublicError(422, "Select at least one supported source file or medical folder.")

    esr = open_case(state, esr_id)
    now = timestamp()
    doc_ids = []
    for doc in uploads:
        doc_id = queue_document(db, state, esr, doc.filename, doc.content, now,
                                actor_id=_user.user_id, inspection=doc)
        doc_ids.append(doc_id)
    next_state = save_state(db, state, esr["id"])
    for document_id in doc_ids:
        capture(db, _user, "document.changed", "source_uploaded", esr=esr_id, resource=document_id)
    db.commit()
    return {"esrId": esr_id, "documentId": doc_ids[0] if doc_ids else None, "documentIds": doc_ids, "state": intake_state_view(db, _user, next_state)}


@router.post("/esrs/{esr_id}/documents/{document_id}/retry", status_code=202)
def retry_document(esr_id: str, document_id: str, _user: CurrentUser = Depends(intake_actor),
                   db: Session = Depends(get_db)) -> dict:
    if not has_permission(_user, "document:upload"):
        raise PublicError(403, "Document processing is not permitted for this account.")
    state = get_state(db)
    intake_case(db, _user, esr_id, state)
    esr = open_case(state, esr_id)
    doc = state["evidenceDocumentsById"].get(document_id)
    if not doc or doc["esrId"] != esr_id:
        raise PublicError(404, "Document not found.")
    job = db.get(OutboxJob, document_id.removeprefix("doc-"))
    if doc.get("isExcluded") or document_id not in esr["evidenceDocumentIds"]:
        raise PublicError(422, "Select an attached document.")
    processing = doc.get("processing") or {}
    retry_ocr = "OCR_TEXT_EMPTY" in (processing.get("reasonCodes") or []) or bool(doc.get("unreadablePageCount"))
    allowed_status = {"failed", "blocked", "completed"} if retry_ocr else {"failed", "blocked"}
    if not job or job.status not in allowed_status or job.task_name != TASK_NAME:
        raise PublicError(409, "Only a document with a retryable processing error can be retried.")
    payload = dict(job.payload or {})
    if payload.get("documentId") != document_id:
        raise PublicError(404, "Document not found.")
    digest = str(doc.get("sourceHash") or "")
    if not doc.get("security"):
        filename, content = old_job_contents(job, digest)
        inspection = inspect_original(filename, content, synthetic=True, intake=True)
        doc["security"] = store_original(db, inspection, document_id, esr_id, _user.user_id)
    else:
        verified_original(db, document_id, esr_id, digest, doc=doc)
    job.payload = {
        "documentId": document_id, "sha256": digest, "esrId": esr_id,
        "authorizedActor": _user.user_id, "authorizedPermissions": ["document:upload"],
    }
    now = timestamp()
    summary_only = bool(not retry_ocr and processing.get("aiUnavailable") and processing.get("allPages"))
    if summary_only:
        from app.security.ai.policy import COMMON_PERMISSIONS
        from app.security.ai.runtime import external_provider_configured

        required = COMMON_PERMISSIONS | {"document:upload"}
        if not all(has_permission(_user, permission) for permission in required):
            raise PublicError(403, "AI summary refresh is not permitted for this account.")
        if not external_provider_configured():
            raise PublicError(503, "AI summary refresh is currently unavailable.")
        verified_original(db, document_id, esr_id, digest, doc=doc, disclosure=True)
        job.payload = {**job.payload, "summaryOnly": True, "authorizedPermissions": sorted(required)}
    else:
        touch(doc, now, classificationStatus="queued", processing={**processing, "provider": settings.intake_provider, "status": "queued"})
        touch(esr, now, intakeStatus="processing")
    job.status = "queued"
    next_state = save_state(db, state, esr["id"])
    capture(db, _user, "document.changed", "document_requeued", esr=esr_id, resource=document_id)
    db.commit()
    return {"esrId": esr_id, "documentId": document_id, "state": intake_state_view(db, _user, next_state)}


@router.get("/esrs/{esr_id}/documents/{document_id}/original")
def download_original(
    esr_id: str, document_id: str, user: CurrentUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    if settings.app_env != "dev" or user.role != "staff" or not has_permission(user, "document:read"):
        raise SecurityRejection(404, "document_access_denied", "Document not found.")
    state = get_state(db, initialize=False)
    intake_case(db, user, esr_id, state)
    doc = (state.get("evidenceDocumentsById") or {}).get(document_id)
    if not doc or doc.get("esrId") != esr_id:
        raise SecurityRejection(404, "document_access_denied", "Document not found.")
    original = verified_original(db, document_id, esr_id, str(doc.get("sourceHash") or ""), doc=doc)
    if original.file_format == ".pdf" and inspect_binary(".pdf", original.content, intake=True)["previewOnly"]:
        raise SecurityRejection(
            409, "document_pdf_preview_only",
            "This PDF contains interactive features. Its text is available in the workspace.",
        )
    revalidate_staff_access(db, user, state, {esr_id})
    from app.security.documents.policy import MEDIA_TYPES, safe_filename

    filename = quote(redact_text(safe_filename(original.display_filename)), safe="")
    response = Response(
        content=original.content,
        media_type=sorted(MEDIA_TYPES[original.file_format])[0],
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
    prepared(db, user, "original_download", esr=esr_id, resource=document_id)
    return response


@router.post("/esrs/{esr_id}/documents/{document_id}/reinspect")
def reinspect_document(
    esr_id: str, document_id: str, user: CurrentUser = Depends(intake_actor),
    db: Session = Depends(get_db),
) -> dict:
    if not (has_permission(user, "document:upload") and has_permission(user, "document:review")):
        raise SecurityRejection(404, "document_access_denied", "Document not found.")
    state = get_state(db, initialize=False)
    intake_case(db, user, esr_id, state)
    doc = (state.get("evidenceDocumentsById") or {}).get(document_id)
    if not doc or doc.get("esrId") != esr_id:
        raise SecurityRejection(404, "document_access_denied", "Document not found.")
    digest = str(doc.get("sourceHash") or "")
    original = verified_original(db, document_id, esr_id, digest, doc=doc, require_approval=False)
    if settings.document_scanner == "synthetic" and original.scan_status != ScanStatus.SYNTHETIC:
        raise SecurityRejection(503, "document_real_scan_required", "Real document inspection is required.")
    now = timestamp()
    try:
        inspection = inspect_original(
            original.display_filename, original.content, synthetic=True, intake=True,
        )
        scan = inspection.scan
        original.scan_status = scan.status
        original.scanner_engine = scan.engine
        original.scanner_signatures = scan.signatures
        original.policy_version = POLICY_VERSION + "-intake"
        failure = None
    except SecurityRejection as exc:
        original.scan_status = "rejected" if exc.status_code == 422 else "security_error"
        original.scanner_engine = ""
        original.scanner_signatures = ""
        failure = exc
    original.inspected_at = datetime.fromisoformat(now)
    touch(doc, now, security={
        **(doc.get("security") or {}),
        "status": original.scan_status, "policyVersion": original.policy_version, "originalId": document_id,
    })
    revalidate_staff_access(db, user, state, {esr_id})
    save_next_state(db, state["revision"], state)
    capture(db, user, "document.changed", "original_reinspected", esr=esr_id,
            resource=document_id, resulting_state=str(original.scan_status))
    db.commit()
    if failure is not None:
        raise failure
    return {"documentId": document_id, "status": original.scan_status}


