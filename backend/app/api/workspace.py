import hashlib
import json
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field, JsonValue
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import CurrentUser, get_current_user, has_permission
from app.models import CaseAccessGrant, CaseOrganization, IdempotencyRecord, OutboxJob
from app.security.errors import PublicError
from app.security.documents.access import model_evidence_scope, verify_staff_evidence
from app.security.documents.storage import store_original
from app.security.documents.uploads import clinical_upload
from app.security.authorization import (project_workspace, require_case_access,
                                        require_clinical_assignment, resolve_argument_esrs,
                                        resolve_entity_esr, revalidate_staff_access,
                                        validate_engine_case_changes, verified_examiner_id)
from app.security.policy import opaque_id
from app.security.privacy import PrivateJSONResponse, project_fields
from app.services.clinical_pipeline import run_clinical_pipeline, with_clinical_view
from app.services.intake_store import (
    INTAKE_COMMANDS,
    TRIAGE_TASK_NAME,
    apply_intake_command,
    enqueue_triage_job,
    timestamp,
)
from app.services.intake_view import with_intake_views
from app.services.scheduling import (
    SCHEDULING_COMMANDS,
    apply_scheduling_command,
    find_coordinated_scheduling_matches,
    find_scheduling_matches,
    with_scheduling_view,
)
from app.services.stage_ai import STAGE_TASKS, generate_stage_review
from app.services.triage import TRIAGE_COMMANDS, apply_triage_command, with_triage_view
from app.services.triage_pipeline import run_triage_pipeline_for_state
from app.services.va_dbq_catalog import reference_forms
from app.services.workspace_store import get_state, run_engine, save_next_state

router = APIRouter(tags=["Workspace"], default_response_class=PrivateJSONResponse)


def workflow_error(status_code: int, outcome: dict) -> HTTPException:
    if outcome.get("safeForApi") is True and isinstance(outcome["error"], str):
        return PublicError(status_code, outcome["error"])
    return HTTPException(status_code)

COMMAND_ROLES = {
    **dict.fromkeys(("reviewIntakeException", "recordIntakeReceipt",
                     "completeDocumentProcessing", "validateIntake", "updateDocumentCategory"), "intake"),
    **dict.fromkeys(TRIAGE_COMMANDS, "case-builder"),
    **dict.fromkeys(("recordOutreach", "holdAppointment", "holdCoordinatedAppointments", "confirmAppointment",
                     "setSchedulingDistanceLimit", "recordAppointmentLogistics",
                     "verifyVeteranLocation", "rescheduleAppointment", "cancelAppointment"), "scheduler"),
    **dict.fromkeys(("saveDBQDraft", "validateDBQ", "reviewDiagnostic", "recordDiagnosticResult",
                     "completeClinicalReview", "recordExamEncounter", "recordDiagnosticException", "resubmitCorrection",
                     "returnClinicalToScheduling"), "clinician"),
    **dict.fromkeys(("requestCorrection", "addQAFinding", "resolveQAFinding",
                     "approveQAReview", "runQAChecklist"), "qa"),
    **dict.fromkeys(("ensureResultsPackage", "validateResultsPackage", "prepareResultsPackage",
                     "createReconciliationTask", "completeReconciliationTask", "recordDeliveryReview", "simulatePackageTransmission",
                     "recordSimulatedPackageResponse", "recordSimulatedContentionCancellation",
                     "uploadContentionDocuments", "sendContentionRap", "createLinkedReworkESR",
                     "assessReworkESR", "updateReworkRootCause",
                     "closeESR"), "delivery"),
    "decideInsight": "admin",
}


class Command(BaseModel):
    action: str = Field(max_length=55)
    args: list[JsonValue] = Field(max_length=8)
    revision: int = Field(ge=0)


class AIReviewRequest(BaseModel):
    stage: str = Field(max_length=40)
    entityId: str = Field(min_length=1, max_length=200)


class SchedulingMatchRequest(BaseModel):
    requirementIds: list[str] = Field(min_length=1, max_length=12)
    facilityId: str | None = Field(default=None, max_length=64)
    examinerId: str | None = Field(default=None, max_length=64)


class CoordinatedMatchRequest(BaseModel):
    esrId: str = Field(min_length=1, max_length=64)
    requirementIds: list[str] | None = None


def workspace_reader(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if user.role == "staff" and not has_permission(user, "case:read"):
        raise PublicError(403, "Case access is not assigned.")
    if user.role != "staff":
        raise PublicError(403, "This workflow view is not available for this account.")
    return user


def _with_all_views(state: dict) -> dict:
    from app.services.workspace_store import WORKSPACE_MAPS

    state = {**{key: {} for key in WORKSPACE_MAPS}, **state}
    return with_clinical_view(with_scheduling_view(with_triage_view(with_intake_views(state))))


@router.get("/runtime")
def runtime() -> dict:
    development = settings.app_env == "dev"
    result = {"mode": settings.app_env, "authRequired": settings.auth_required,
              "simulationEnabled": development,
              "aiEnabled": development and settings.intake_provider == "azure-openai"}
    if development:
        result.update(authRegistrationEnabled=settings.auth_registration_mode == "self-register",
                      authPasswordMinLength=settings.auth_password_min_length,
                      authPasswordMaxLength=settings.auth_password_max_length,
                      authSessionActivityIntervalSeconds=settings.auth_session_activity_update_seconds)
    return result


@router.get("/workspace")
def get_workspace(db: Session = Depends(get_db),
                  _user: CurrentUser = Depends(get_current_user)) -> dict:
    state = get_state(db, initialize=False)
    if _user.role not in {"staff", "va", "claimant"}:
        raise PublicError(403, "This workspace view is not available for this account.")
    projected = project_workspace(db, _user, state)
    # Portal projections are already deliberately minimal. The staff workbench
    # view builders add queue aggregates and must never run over those views.
    if settings.app_env != "dev" or _user.role != "staff":
        return projected
    return _with_all_views(projected)


@router.get("/workspace/work-items/{work_id}")
def get_work_item(work_id: str, db: Session = Depends(get_db),
                  _user: CurrentUser = Depends(workspace_reader)) -> dict:
    if settings.app_env != "dev":
        raise PublicError(503, "Stage workbenches require configured production services.")
    state = get_state(db, initialize=False)
    esr_id = resolve_entity_esr(state, work_id)
    if not esr_id:
        raise PublicError(404, "Work item not found.")
    require_case_access(db, _user, esr_id, state)
    work_item = (state.get("workItemsById") or {}).get(work_id) or {}
    stage_text = str(work_item.get("stage") or "").casefold()
    stage_permissions = (
        ("intake", "document:read"), ("medical triage", "triage:prepare"),
        ("scheduling", "appointment:read"), ("clinical evaluation", "clinical:read"),
        ("internal qa", "qa:review"), ("delivery", "delivery:prepare"),
    )
    needed = next((permission for marker, permission in stage_permissions if marker in stage_text), "case:read")
    if not has_permission(_user, needed):
        raise PublicError(404, "Work item not found.")
    scoped_state = project_workspace(db, _user, state, only_esr=esr_id)
    outcome = run_engine({"action": "$stage-view", "args": [work_id], "state": scoped_state})
    if "error" in outcome:
        raise workflow_error(404, outcome)
    detail = outcome.get("detail") if isinstance(outcome, dict) else None
    if isinstance(detail, dict) and "dbq" in detail and "examId" in detail:
        dbq = detail["dbq"]
        esr_id = dbq.get("esrId")
        exam = (scoped_state.get("examinationsById") or {}).get(detail["examId"]) or {}
        dossier = (scoped_state.get("triageDossiersByEsrId") or {}).get(esr_id) or {}
        packets = dossier.get("packetsByContentionId") or {}
        stage2_gaps = [
            gap
            for cid in dbq.get("contentionIds", [])
            for gap in ((packets.get(cid) or {}).get("rulesEval") or {}).get("evidenceGaps") or []
        ]
        appt = next(
            (
                (scoped_state.get("appointmentsById") or {}).get(aid)
                for aid in exam.get("appointmentIds", [])
                if ((scoped_state.get("appointmentsById") or {}).get(aid) or {}).get("status") in {"confirmed-locally", "completed"}
            ),
            None,
        )
        fac = (state.get("facilitiesById") or {}).get(appt.get("facilityId")) if appt else None
        detail["stage2Summary"] = dossier.get("overallMedicalSummary", "")
        detail["stage2Gaps"] = stage2_gaps
        detail["appointment"] = (
            {
                "id": appt["id"],
                "startsAt": appt.get("startsAt"),
                "endsAt": appt.get("endsAt"),
                "modality": appt.get("modality"),
                "status": appt.get("status"),
                "facilityName": (fac or {}).get("name") or appt.get("facilityName") or "",
                "examinerName": detail.get("examiner") or appt.get("examinerName") or "",
            }
            if appt
            else None
        )
        detail["uploadedDbqDocument"] = dbq.get("uploadedDbqDocument")
        detail["validationAlerts"] = dbq.get("validationAlerts", [])
        detail["draftMedicalReview"] = dbq.get("draftMedicalReview")
    return project_fields(outcome)


@router.get("/workspace/source-records")
def get_source_records(
    stage: Literal["Medical Triage", "Scheduling", "Clinical Evaluation", "Internal QA", "VA Delivery & Review"],
    _user: CurrentUser = Depends(workspace_reader),
) -> dict:
    if settings.app_env != "dev":
        raise PublicError(404, "Reference records are unavailable in this workspace.")
    return {"events": [],
            "forms": reference_forms() if stage in {"Clinical Evaluation", "Internal QA"} else []}


@router.post("/workspace/ai-review")
def ai_review(body: AIReviewRequest, db: Session = Depends(get_db),
              _user: CurrentUser = Depends(workspace_reader)) -> dict:
    if settings.app_env != "dev":
        raise PublicError(404, "AI review is unavailable in this workspace.")
    if body.stage not in STAGE_TASKS:
        raise PublicError(422, "Choose a workflow stage.")
    if not has_permission(_user, "ai:review"):
        raise PublicError(403, "AI review is not permitted for this account.")
    if settings.intake_provider != "azure-openai":
        raise PublicError(503, "AI review is not enabled for this workspace.")
    from app.security.roles import STAGE_PERMISSION

    stage_permission = STAGE_PERMISSION.get(body.stage)
    if not stage_permission or not has_permission(_user, stage_permission):
        raise PublicError(404, "Work item not found.")
    state = get_state(db, initialize=False)
    esr_id = resolve_entity_esr(state, body.entityId)
    if not esr_id:
        raise PublicError(404, "Work item not found.")
    require_case_access(db, _user, esr_id, state)
    verify_staff_evidence(db, _user, state, esr_id, disclosure=True)
    safe_state = project_workspace(db, _user, state, only_esr=esr_id)
    db.close()
    with model_evidence_scope(db, _user, state, esr_id):
        result = generate_stage_review(safe_state, body.stage, body.entityId)
    latest = get_state(db, initialize=False)
    revalidate_staff_access(db, _user, latest, {esr_id})
    verify_staff_evidence(db, _user, latest, esr_id, disclosure=True)
    return project_fields(result)


@router.post("/workspace/commands")
def apply_command(
    request: Request,
    body: Command,
    idempotency_key: Annotated[UUID, Header()],
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(workspace_reader),
) -> dict:
    if settings.app_env != "dev":
        raise PublicError(503, "This workflow action is unavailable.")
    role = COMMAND_ROLES.get(body.action)
    if role is None:
        raise PublicError(422, "Unknown workspace action.")
    from app.security.roles import ACTION_PERMISSION, WORKFLOW_PERMISSION
    permission = ACTION_PERMISSION.get(body.action, WORKFLOW_PERMISSION.get(role))
    if not permission or not has_permission(user, permission):
        raise PublicError(403, "This role cannot perform that action.")

    queues_ai = body.action in {"validateIntake", "completeClinicalReview"} or (
        body.action == "recordSimulatedPackageResponse" and len(body.args) >= 4
        and body.args[1] == "report-fix" and isinstance(body.args[3], str)
    )
    if queues_ai:
        request.app.state.request_limiter.check(
            "ai", opaque_id("actor", user.user_id), settings.ai_rate_per_minute,
        )

    payload = json.dumps([user.user_id, body.action, body.args], sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(payload.encode()).hexdigest()
    state = get_state(db, initialize=False)
    target_esrs: set[str] = set()
    if body.action == "setSchedulingDistanceLimit":
        if user.workspace_modes:
            raise PublicError(403, "Workspace-wide scheduling settings require a Staff account.")
    else:
        target_esrs = resolve_argument_esrs(state, body.args)
        if not target_esrs:
            raise PublicError(404, "Case not found.")
        if permission.startswith("delivery:"):
            for esr_id in tuple(target_esrs):
                esr = (state.get("esrsById") or {}).get(esr_id) or {}
                details = esr.get("reworkDetails") or {}
                original = details.get("originalEsrId") or esr.get("linkedOriginalEsrId")
                if original and (body.action == "assessReworkESR"
                                 or details.get("reworkRoute") == "technical-delivery-issue"):
                    target_esrs.add(original)
        for target_esr in target_esrs:
            require_case_access(db, user, target_esr, state)
        clinical_actions = {
            "saveDBQDraft", "validateDBQ", "reviewDiagnostic", "recordDiagnosticResult",
            "completeClinicalReview", "recordExamEncounter", "recordDiagnosticException",
            "resubmitCorrection", "returnClinicalToScheduling",
        }
        if body.action in clinical_actions:
            target_id = str(body.args[0]) if body.args else ""
            require_clinical_assignment(db, user, state, target_id)
            if body.action == "completeClinicalReview" and not has_permission(user, "ai:review"):
                raise PublicError(403, "AI review is not permitted for this account.")
    previous = db.get(IdempotencyRecord, str(idempotency_key))
    if previous:
        if previous.response_json["fingerprint"] != fingerprint:
            raise PublicError(409, "The command key was already used for a different operation.")
        return {"state": _with_all_views(project_workspace(db, user, state)),
                "value": project_fields(previous.response_json["value"])}

    if body.revision != state["revision"]:
        raise PublicError(409, "The workspace changed. Review the latest records and retry.")

    manifest = {}
    if body.action in {"validateIntake", "completeDocumentProcessing", "approveQAReview",
                       "runQAChecklist", "ensureResultsPackage", "validateResultsPackage",
                       "prepareResultsPackage", "simulatePackageTransmission", "uploadContentionDocuments",
                       "sendContentionRap", "validateDBQ", "completeClinicalReview"} or (
        permission.startswith("triage:") and body.action not in {"returnToIntake"}
    ):
        for target_esr in target_esrs:
            manifest.update(verify_staff_evidence(db, user, state, target_esr))

    if body.action in {"requestCorrection", "resolveQAFinding", "approveQAReview", "runQAChecklist"} and body.args and isinstance(body.args[0], str):
        from app.services.qa_rules import check_independent_qa_reviewer, enforce_backend_qa_approval
        target_id = body.args[0]
        if body.action in {"requestCorrection", "resolveQAFinding"}:
            finding_obj = (state.get("qaFindingsById") or {}).get(target_id) or {}
            review_obj = (state.get("qaReviewsById") or {}).get(finding_obj.get("qaReviewId") or "")
        else:
            review_obj = (state.get("qaReviewsById") or {}).get(target_id)
        if review_obj:
            examiner_id = verified_examiner_id(db, user.user_id)
            check_independent_qa_reviewer(state, review_obj, user.user_id, user.role, examiner_id)
        if body.action == "resolveQAFinding" and finding_obj.get("origin") == "deterministic":
            ck = finding_obj.get("checkKey")
            chk = next((c for c in (review_obj or {}).get("checks") or [] if c.get("key") == ck), None)
            if chk and chk.get("status") == "failed":
                raise HTTPException(
                    422,
                    f"Cannot manually resolve failed deterministic rule '{chk.get('ruleId') or ck}'. Return DBQ to Stage 4 or fix the underlying deficiency first.",
                )
        if body.action == "approveQAReview":
            note_arg = str(body.args[1]) if len(body.args) > 1 and isinstance(body.args[1], str) else ""
            override_arg = body.args[2] if len(body.args) > 2 else False
            approval_meta = enforce_backend_qa_approval(
                db, state, target_id, user.user_id, user.role, note_arg, override_arg,
                actor_examiner_id=examiner_id,
            )
        else:
            approval_meta = None
    else:
        approval_meta = None

    STAGE6_GUARDED_ACTIONS = {
        "validateResultsPackage", "prepareResultsPackage", "simulatePackageTransmission",
        "uploadContentionDocuments", "sendContentionRap", "createLinkedReworkESR",
        "assessReworkESR", "updateReworkRootCause", "closeESR",
    }
    if body.action in STAGE6_GUARDED_ACTIONS:
        from app.services.qa_rules import enforce_backend_stage6_delivery
        stage6_meta = enforce_backend_stage6_delivery(db, state, body.action, body.args, user.user_id, user.role)
    else:
        stage6_meta = {}

    if body.action in {
        "prepareResultsPackage", "simulatePackageTransmission", "uploadContentionDocuments",
        "sendContentionRap",
    }:
        package_id = str(body.args[0])
        recorded = (state.get("documentSecurityManifestsByPackageId") or {}).get(package_id)
        if body.action in {"simulatePackageTransmission", "sendContentionRap"} and (
            (manifest or recorded) and manifest != recorded
        ):
            raise PublicError(409, "Document versions changed. Verify the package before delivery.")

    if body.action in INTAKE_COMMANDS:
        outcome = apply_intake_command(state, body.action, body.args, user.user_id)
    elif body.action in TRIAGE_COMMANDS:
        outcome = apply_triage_command(state, body.action, body.args, user.user_id)
        # Release any Stage 3 DB slots belonging to appointments cancelled by Stage 2 evidence invalidation
        for appt in (outcome["state"].get("appointmentsById") or {}).values():
            if appt.get("status") == "cancelled" and appt.get("invalidationReason") and appt.get("slotId"):
                from sqlalchemy import update as sql_update

                from app.models import Stage3TimeSlot
                db.execute(
                    sql_update(Stage3TimeSlot)
                    .where(Stage3TimeSlot.slot_id == appt["slotId"])
                    .values(slot_status="available")
                )
    elif body.action in SCHEDULING_COMMANDS:
        outcome = apply_scheduling_command(db, state, body.action, body.args, user.user_id)
    else:
        outcome = run_engine({"action": body.action, "args": body.args, "state": state,
                              "actorId": user.user_id})
        if "state" in outcome:
            validate_engine_case_changes(state, outcome["state"], target_esrs)
    if "error" in outcome:
        raise workflow_error(422, outcome)
    next_state = outcome["state"]
    if body.action == "validateIntake" and body.args and isinstance(body.args[0], str):
        from app.services.triage_store import compute_current_esr_digest
        esr_id = body.args[0]
        enqueue_triage_job(
            db,
            esr_id,
            actor_id=user.user_id,
            force=True,
            evidence_digest=compute_current_esr_digest(next_state, esr_id),
        )
    elif body.action == "completeClinicalReview" and body.args and isinstance(body.args[0], str):
        from app.services.qa_pipeline import enqueue_qa_audit_job
        dbq_id = body.args[0]
        qa_review = next(
            (r for r in (next_state.get("qaReviewsById") or {}).values() if r.get("dbqId") == dbq_id),
            None,
        )
        if qa_review:
            qa_review["qaProcessing"] = {"status": "queued", "queuedAt": timestamp(), "versionId": qa_review.get("versionId")}
            enqueue_qa_audit_job(db, qa_review["id"], actor_id=user.user_id,
                                 required_permissions=("clinical:attest", "ai:review"), force=True)
    elif body.action == "recordSimulatedPackageResponse" and len(body.args) >= 4 and body.args[1] == "report-fix" and isinstance(body.args[3], str):
        from app.services.qa_pipeline import enqueue_qa_audit_job
        dbq_id = body.args[3]
        qa_review = next(
            (r for r in (next_state.get("qaReviewsById") or {}).values() if r.get("dbqId") == dbq_id),
            None,
        )
        if qa_review:
            qa_review["qaProcessing"] = {"status": "queued", "queuedAt": timestamp(), "versionId": qa_review.get("versionId")}
            enqueue_qa_audit_job(db, qa_review["id"], actor_id=user.user_id,
                                 required_permissions=("clinical:attest", "ai:review"), force=True)
    elif body.action == "runQAChecklist" and body.args and isinstance(body.args[0], str):
        from app.services.qa_pipeline import record_qa_audit_event
        from app.services.qa_rules import run_deterministic_qa_rules
        review_id = body.args[0]
        if review_id in (next_state.get("qaReviewsById") or {}):
            res = run_deterministic_qa_rules(db, next_state, review_id)
            record_qa_audit_event(db, user.user_id, "qa-checklist-run", review_id, {
                "reviewId": review_id, "failedCount": res["failedCount"], "ruleVersion": res["ruleVersion"],
            })
    elif body.action == "approveQAReview" and body.args and isinstance(body.args[0], str):
        from app.services.qa_pipeline import record_qa_audit_event
        from app.services.qa_rules import compute_qa_evidence_digest
        review_id = body.args[0]
        approved_rev = (next_state.get("qaReviewsById") or {}).get(review_id)
        final_digest = compute_qa_evidence_digest(next_state, review_id) or (approval_meta or {}).get("evidenceDigest")
        if approved_rev and approval_meta:
            approved_rev["evidenceDigest"] = final_digest
            approved_rev["approvedEvidenceDigest"] = final_digest
            approved_rev["ruleVersion"] = approval_meta["ruleVersion"]
            approved_rev["isStale"] = False
            if isinstance(review_obj, dict) and review_obj.get("manualAiOverride"):
                approved_rev["manualAiOverride"] = review_obj["manualAiOverride"]
        record_qa_audit_event(db, user.user_id, "qa-review-approved", review_id, {
            "reviewId": review_id,
            "dbqId": (approved_rev or {}).get("dbqId"),
            "versionId": (approved_rev or {}).get("versionId"),
            "evidenceDigest": final_digest,
            "ruleVersion": (approval_meta or {}).get("ruleVersion"),
            "manualAiOverride": bool((approval_meta or {}).get("manualAiOverride")),
        })
    elif body.action in {"requestCorrection", "addQAFinding", "resolveQAFinding"} and body.args and isinstance(body.args[0], str):
        from app.services.qa_pipeline import record_qa_audit_event
        record_qa_audit_event(db, user.user_id, f"qa-{body.action}", body.args[0], {"targetId": body.args[0]})
    elif body.action in {"recordDiagnosticResult", "recordDiagnosticException"} and body.args and isinstance(body.args[0], str):
        from app.services.qa_rules import invalidate_stale_qa_reviews
        order = (next_state.get("diagnosticOrdersById") or {}).get(body.args[0]) or {}
        exam = (next_state.get("examinationsById") or {}).get(order.get("examinationId") or "") or {}
        if order.get("esrId") and exam.get("requiredDbqIds"):
            invalidate_stale_qa_reviews(
                next_state,
                order["esrId"],
                timestamp(),
                f"Diagnostic order '{order.get('testName', order.get('id'))}' updated.",
                affected_dbq_ids=set(exam.get("requiredDbqIds") or []),
            )
    revalidate_staff_access(db, user, state, target_esrs)
    if body.action == "prepareResultsPackage" or (
        body.action == "uploadContentionDocuments"
        and (len(body.args) < 3 or not body.args[2])
    ):
        next_state.setdefault("documentSecurityManifestsByPackageId", {})[package_id] = manifest
    if body.action == "createLinkedReworkESR":
        original_id = stage6_meta.get("esrId")
        new_id = (outcome.get("value") or {}).get("reworkEsrId")
        original = db.get(CaseOrganization, original_id) if original_id else None
        new_case = next_state.get("esrsById", {}).get(new_id) or {}
        if (not original or original_id not in target_esrs or not new_id
                or new_id in state.get("esrsById", {})
                or new_case.get("linkedOriginalEsrId") != original_id):
            raise PublicError(409, "The new rework case could not be assigned to the original case organization.")
        db.add(CaseOrganization(esr_id=new_id, organization_id=original.organization_id,
                                assigned_by=user.user_id))
        db.add(CaseAccessGrant(account_id=user.user_id, esr_id=new_id, organization_id=original.organization_id,
                               granted_by=user.user_id))
    save_next_state(db, body.revision, next_state)
    if body.action in {
        "ensureResultsPackage", "validateResultsPackage", "prepareResultsPackage",
        "uploadContentionDocuments", "sendContentionRap", "createLinkedReworkESR",
        "assessReworkESR", "updateReworkRootCause", "closeESR",
    }:
        from app.models import Stage6DeliveryOperation
        from app.services.qa_pipeline import record_qa_audit_event
        ref = str(body.args[0]) if body.args else "stage6"
        if stage6_meta.get("dbOpKind") and stage6_meta.get("dbOpKey"):
            db.add(Stage6DeliveryOperation(
                esr_id=str(stage6_meta.get("esrId") or ref)[:80],
                operation_kind=str(stage6_meta["dbOpKind"])[:64],
                idempotency_key=str(stage6_meta["dbOpKey"])[:160],
                status="completed",
                result_summary={"action": body.action, "actorId": user.user_id},
            ))
        record_qa_audit_event(
            db,
            user.user_id,
            f"stage6-{body.action}",
            ref[:64],
            {"action": body.action, "targetRef": ref[:64], "esrId": stage6_meta.get("esrId") or (outcome.get("value") or {}).get("reworkEsrId")},
        )
    db.add(IdempotencyRecord(key=str(idempotency_key), response_json={
        "fingerprint": fingerprint, "value": project_fields(outcome["value"]),
    }))
    db.commit()
    return {"value": project_fields(outcome["value"]),
            "state": _with_all_views(project_workspace(db, user, next_state))}


@router.post("/scheduling/match")
def match_scheduling_options(
    body: SchedulingMatchRequest,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(workspace_reader),
) -> dict:
    if settings.app_env != "dev":
        raise PublicError(503, "This workflow action is unavailable.")
    if not (has_permission(user, "appointment:read") or has_permission(user, "triage:approve")):
        raise PublicError(403, "This role cannot search scheduling matches.")
    state = get_state(db, backfill_requests=False, load_practice=False)
    for requirement_id in body.requirementIds:
        esr_id = resolve_entity_esr(state, requirement_id)
        if not esr_id:
            raise PublicError(404, "Scheduling requirement not found.")
        require_case_access(db, user, esr_id, state)
    return project_fields(find_scheduling_matches(
        db, state, body.requirementIds, facility_id=body.facilityId, examiner_id=body.examinerId
    ))


@router.post("/scheduling/match-coordinated")
def match_coordinated_scheduling(
    body: CoordinatedMatchRequest,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(workspace_reader),
) -> dict:
    if settings.app_env != "dev":
        raise PublicError(503, "This workflow action is unavailable.")
    if not (has_permission(user, "appointment:read") or has_permission(user, "triage:approve")):
        raise PublicError(403, "This role cannot search scheduling matches.")
    state = get_state(db, backfill_requests=False, load_practice=False)
    require_case_access(db, user, body.esrId, state)
    for requirement_id in body.requirementIds or []:
        if resolve_entity_esr(state, requirement_id) != body.esrId:
            raise PublicError(404, "Scheduling requirement not found.")
    return project_fields(find_coordinated_scheduling_matches(
        db, state, body.esrId, requirement_ids=body.requirementIds
    ))


@router.post("/triage/esrs/{esr_id}/prepare")
def prepare_triage_dossier(
    esr_id: str,
    force: bool = False,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(workspace_reader),
) -> dict:
    if settings.app_env != "dev":
        raise PublicError(503, "This workflow action is unavailable.")
    if not (has_permission(user, "triage:prepare") or has_permission(user, "intake:validate")
            or has_permission(user, "clinical:attest")):
        raise PublicError(403, "This role cannot prepare triage dossiers.")
    state_for_access = get_state(db, initialize=False)
    require_case_access(db, user, esr_id, state_for_access)
    if not has_permission(user, "ai:review"):
        raise PublicError(403, "AI-assisted triage is not permitted for this account.")
    from copy import deepcopy

    from app.services.intake_store import timestamp
    from app.services.triage_store import (
        compute_current_esr_digest,
        esr_triage_lock,
        finalize_triage_job,
        merge_stage2_result_into_state,
        persist_stage2_normalized,
        register_or_reuse_triage_job,
    )

    with esr_triage_lock(esr_id):
        initial_state = get_state(db)
        esr = (initial_state.get("esrsById") or {}).get(esr_id)
        if not esr or esr.get("intakeStatus") not in {"ready-for-triage", "completed"}:
            raise PublicError(404, "Validated ESR not found in Medical Triage.")
        verify_staff_evidence(db, user, initial_state, esr_id)

        expected_digest = compute_current_esr_digest(initial_state, esr_id)
        existing_proc = esr.get("triageProcessing") or {}
        existing_dossier = (initial_state.get("triageDossiersByEsrId") or {}).get(esr_id)
        if (
            not force
            and existing_proc.get("status") == "completed"
            and existing_dossier
            and existing_dossier.get("sourceDigest") == expected_digest
            and (settings.intake_provider != "azure-openai" or existing_dossier.get("aiAttempted"))
        ):
            return {"ok": True, "esrId": esr_id, "state": _with_all_views(project_workspace(db, user, initial_state))}

        triage_job, _ = register_or_reuse_triage_job(
            db, esr_id, expected_digest, worker_lease=f"http:{user.user_id}"
        )
        triage_job_id = triage_job.job_id
        db.commit()

        # Run slow NLP + LLM pipeline ONCE outside snapshot commit retry loop
        computed_state = deepcopy(initial_state)
        try:
            with model_evidence_scope(db, user, initial_state, esr_id):
                dossier = run_triage_pipeline_for_state(
                    computed_state,
                    esr_id,
                    allow_llm=(settings.intake_provider == "azure-openai"),
                    force=force,
                )
        except Exception:
            finalize_triage_job(db, triage_job_id, "failed", last_error="Triage preparation could not be completed.")
            db.commit()
            raise

        # Atomic merge onto latest snapshot state (checks evidence version; retries only the save, never the LLM)
        for _ in range(5):
            db.expire_all()
            latest_state = get_state(db)
            revalidate_staff_access(db, user, latest_state, {esr_id})
            verify_staff_evidence(db, user, latest_state, esr_id)
            latest_esr = (latest_state.get("esrsById") or {}).get(esr_id)
            if not latest_esr:
                finalize_triage_job(db, triage_job_id, "completed")
                db.commit()
                raise PublicError(404, "Validated ESR not found in Medical Triage.")

            now = timestamp()
            current_digest = compute_current_esr_digest(latest_state, esr_id)
            evidence_changed = bool(expected_digest and current_digest and current_digest != expected_digest)
            revision = latest_state["revision"]
            merge_stage2_result_into_state(
                latest_state,
                esr_id,
                computed_state,
                dossier,
                now,
                mark_stale=evidence_changed,
            )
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
                    document_count=len(latest_esr.get("evidenceDocumentIds") or []),
                    is_stale=evidence_changed,
                )
            finalize_triage_job(db, triage_job_id, "stale" if evidence_changed else "completed")
            if evidence_changed:
                enqueue_triage_job(db, esr_id, actor_id=user.user_id, force=True, evidence_digest=current_digest)
            try:
                save_next_state(db, revision, latest_state)
                db.commit()
                return {"ok": True, "esrId": esr_id, "state": _with_all_views(project_workspace(db, user, latest_state))}
            except HTTPException as exc:
                if exc.status_code != 409:
                    raise
                db.rollback()
    raise PublicError(409, "The workspace changed while preparing triage. Please retry.")


class ClinicalValidateRequest(BaseModel):
    values: dict[str, JsonValue] | None = None


@router.post("/clinical/{dbq_id}/upload-dbq")
def upload_clinical_dbq(
    dbq_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(workspace_reader),
) -> dict:
    if settings.app_env != "dev":
        raise PublicError(503, "This workflow action is unavailable.")
    if not has_permission(user, "clinical:edit"):
        raise PublicError(403, "Only clinicians can upload completed DBQ reports.")
    initial_state = get_state(db, initialize=False)
    if dbq_id not in (initial_state.get("dbqsById") or {}):
        raise PublicError(404, "DBQ record not found.")
    require_clinical_assignment(db, user, initial_state, dbq_id)
    upload = clinical_upload(file)

    for _ in range(3):
        state = get_state(db)
        dbq = (state.get("dbqsById") or {}).get(dbq_id)
        if not dbq:
            raise PublicError(404, "DBQ record not found.")
        if dbq.get("signedVersionId") and dbq.get("signedVersionId") == dbq.get("currentVersionId"):
            raise PublicError(409, "A signed DBQ revision cannot be replaced.")
        revision = state["revision"]
        verify_staff_evidence(db, user, state, dbq["esrId"])
        with model_evidence_scope(db, user, state, dbq["esrId"], upload=upload):
            graph_out = run_clinical_pipeline(
                state,
                dbq_id,
                mode="uploaded-dbq",
                uploaded_dbq_file={"filename": upload.filename, "content": upload.content},
            )
        extracted = graph_out.get("extracted_values") or {}
        if any(str(v or "").strip() for v in extracted.values()):
            outcome = run_engine({"action": "saveDBQDraft", "args": [dbq_id, extracted], "state": state, "actorId": user.user_id})
            if "error" in outcome:
                raise workflow_error(422, outcome)
            state = outcome["state"]
        dbq_next = state["dbqsById"][dbq_id]
        previous_id = (dbq.get("uploadedDbqDocument") or {}).get("originalId")
        dbq_next["uploadedDbqDocument"] = {
            **store_original(db, upload, f"doc-{uuid4()}", dbq["esrId"], user.user_id,
                             resource_id=dbq_id, previous_id=previous_id),
            "sha256": hashlib.sha256(upload.content).hexdigest(),
            "filename": upload.filename,
            "uploadedAt": timestamp(),
            "uploadedBy": user.user_id,
            "pageCount": len(graph_out.get("parsed_dbq_pages") or {}),
            "detectedClaimantName": graph_out.get("detected_claimant_name", ""),
        }
        version = (state.get("dbqVersionsById") or {}).get(dbq_next.get("currentVersionId"))
        if version:
            version["uploadedDbqDocument"] = dict(dbq_next["uploadedDbqDocument"])
        dbq_next["validationAlerts"] = graph_out.get("validation_alerts") or []
        dbq_next["draftMedicalReview"] = graph_out.get("draft_medical_review")
        try:
            revalidate_staff_access(db, user, initial_state, {str(dbq["esrId"])})
            save_next_state(db, revision, state)
            db.commit()
            return {
                "ok": True,
                "dbqId": dbq_id,
                "extractedValues": project_fields(extracted),
                "validationAlerts": project_fields(dbq_next["validationAlerts"]),
                "draftMedicalReview": project_fields(dbq_next["draftMedicalReview"]),
                "state": _with_all_views(project_workspace(db, user, state)),
            }
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            db.rollback()
    raise PublicError(409, "The workspace changed while uploading the DBQ. Please retry.")


@router.post("/clinical/{order_id}/upload-diagnostic")
def upload_clinical_diagnostic(
    order_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(workspace_reader),
) -> dict:
    if settings.app_env != "dev":
        raise PublicError(503, "This workflow action is unavailable.")
    if not has_permission(user, "clinical:edit"):
        raise PublicError(403, "Only clinicians can upload diagnostic reports.")
    initial_state = get_state(db, initialize=False)
    if order_id not in (initial_state.get("diagnosticOrdersById") or {}):
        raise PublicError(404, "Diagnostic order not found.")
    require_clinical_assignment(db, user, initial_state, order_id)
    upload = clinical_upload(file)

    from app.services.clinical_pipeline import _parse_diagnostic_uploads
    parsed_list = _parse_diagnostic_uploads([{
        "orderId": order_id, "filename": upload.filename, "content": upload.content,
    }])
    parsed = parsed_list[0]
    if not parsed.get("readable"):
        raise HTTPException(422, parsed.get("error") or "The uploaded diagnostic file could not be read.")

    for _ in range(3):
        state = get_state(db)
        order = (state.get("diagnosticOrdersById") or {}).get(order_id)
        if not order:
            raise PublicError(404, "Diagnostic order not found.")
        verify_staff_evidence(db, user, state, order["esrId"])
        revision = state["revision"]
        args = [order_id, parsed["summary"], f"{parsed['filename']} ({parsed['pageCount']}p)"]
        if parsed.get("reportedFlag"):
            args.append(parsed["reportedFlag"])
        outcome = run_engine({"action": "recordDiagnosticResult", "args": args, "state": state, "actorId": user.user_id})
        if "error" in outcome:
            raise workflow_error(422, outcome)
        state = outcome["state"]
        exam = (state.get("examinationsById") or {}).get(order["examinationId"]) or {}
        result_ids = state["diagnosticOrdersById"][order_id].get("resultIds") or []
        result_id = result_ids[-1] if result_ids else None
        result = (state.get("diagnosticResultsById") or {}).get(result_id)
        if result is None:
            raise PublicError(409, "The diagnostic result could not be linked.")
        result["uploadedDocument"] = {
            **store_original(db, upload, f"doc-{uuid4()}", order["esrId"], user.user_id,
                             resource_id=result_id),
            "sha256": hashlib.sha256(upload.content).hexdigest(),
        }
        for linked_dbq_id in exam.get("requiredDbqIds", []):
            with model_evidence_scope(db, user, state, order["esrId"], upload=upload):
                graph_out = run_clinical_pipeline(state, linked_dbq_id, mode="digital-form")
            if linked_dbq_id in state.get("dbqsById", {}):
                state["dbqsById"][linked_dbq_id]["validationAlerts"] = graph_out.get("validation_alerts") or []
                state["dbqsById"][linked_dbq_id]["draftMedicalReview"] = graph_out.get("draft_medical_review")
        if parsed.get("classificationUncertain"):
            result["classificationUncertain"] = True
        if exam.get("requiredDbqIds"):
            from app.services.qa_rules import invalidate_stale_qa_reviews
            invalidate_stale_qa_reviews(
                state,
                order["esrId"],
                timestamp(),
                f"Diagnostic report uploaded for order '{order.get('testName', order_id)}'.",
                affected_dbq_ids=set(exam.get("requiredDbqIds") or []),
            )
        try:
            revalidate_staff_access(db, user, initial_state, {str(order["esrId"])})
            save_next_state(db, revision, state)
            db.commit()
            return {"ok": True, "orderId": order_id, "parsed": project_fields(parsed), "state": _with_all_views(project_workspace(db, user, state))}
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            db.rollback()
    raise PublicError(409, "The workspace changed while uploading the diagnostic report. Please retry.")


@router.post("/clinical/{dbq_id}/validate-and-draft")
def validate_and_draft_clinical(
    dbq_id: str,
    body: ClinicalValidateRequest,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(workspace_reader),
) -> dict:
    if settings.app_env != "dev":
        raise PublicError(503, "This workflow action is unavailable.")
    if not has_permission(user, "clinical:edit"):
        raise PublicError(403, "Only clinicians can validate and draft medical reviews.")
    initial_state = get_state(db, initialize=False)
    if dbq_id not in (initial_state.get("dbqsById") or {}):
        raise PublicError(404, "DBQ record not found.")
    require_clinical_assignment(db, user, initial_state, dbq_id)

    for _ in range(3):
        state = get_state(db)
        dbq = (state.get("dbqsById") or {}).get(dbq_id)
        if not dbq:
            raise PublicError(404, "DBQ record not found.")
        verify_staff_evidence(db, user, state, dbq["esrId"])
        revision = state["revision"]
        if body.values is not None:
            outcome = run_engine({"action": "saveDBQDraft", "args": [dbq_id, body.values], "state": state, "actorId": user.user_id})
            if "error" in outcome:
                raise workflow_error(422, outcome)
            state = outcome["state"]
        with model_evidence_scope(db, user, state, dbq["esrId"]):
            graph_out = run_clinical_pipeline(state, dbq_id, mode="digital-form", submitted_values=body.values)
        state["dbqsById"][dbq_id]["validationAlerts"] = graph_out.get("validation_alerts") or []
        state["dbqsById"][dbq_id]["draftMedicalReview"] = graph_out.get("draft_medical_review")
        try:
            revalidate_staff_access(db, user, initial_state, {str(dbq["esrId"])})
            save_next_state(db, revision, state)
            db.commit()
            return {
                "ok": True,
                "dbqId": dbq_id,
                "validationAlerts": project_fields(state["dbqsById"][dbq_id]["validationAlerts"]),
                "draftMedicalReview": project_fields(state["dbqsById"][dbq_id]["draftMedicalReview"]),
                "state": _with_all_views(project_workspace(db, user, state)),
            }
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            db.rollback()
    raise PublicError(409, "The workspace changed while validating. Please retry.")


@router.post("/qa/reviews/{review_id}/audit")
def run_stage5_qa_audit(
    review_id: str,
    force: bool = False,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(workspace_reader),
) -> dict:
    if settings.app_env != "dev":
        raise PublicError(503, "This workflow action is unavailable.")
    if not has_permission(user, "qa:review"):
        raise PublicError(403, "Only QA reviewers can trigger Stage 5 audits.")
    if not has_permission(user, "ai:review"):
        raise PublicError(403, "AI review is not permitted for this account.")
    from app.services.qa_pipeline import run_qa_audit_for_state
    from app.services.qa_rules import check_independent_qa_reviewer

    for _ in range(3):
        state = get_state(db)
        review = (state.get("qaReviewsById") or {}).get(review_id)
        if not review:
            raise PublicError(404, "QA review record not found.")
        esr_id = resolve_entity_esr(state, review_id)
        if not esr_id:
            raise PublicError(404, "QA review record not found.")
        require_case_access(db, user, esr_id, state)
        verify_staff_evidence(db, user, state, esr_id)
        check_independent_qa_reviewer(state, review, user.user_id, user.role,
                                      verified_examiner_id(db, user.user_id))
        revision = state["revision"]
        with model_evidence_scope(db, user, state, esr_id):
            audit_out = run_qa_audit_for_state(
                db,
                state,
                review_id,
                allow_llm=settings.intake_provider == "azure-openai",
                force=force,
            )
        try:
            revalidate_staff_access(db, user, state, {esr_id})
            save_next_state(db, revision, state)
            db.commit()
            return {
                "ok": True,
                "reviewId": review_id,
                **project_fields(audit_out),
                "state": _with_all_views(project_workspace(db, user, state)),
            }
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            db.rollback()
    raise PublicError(409, "The workspace changed during QA audit. Please retry.")
