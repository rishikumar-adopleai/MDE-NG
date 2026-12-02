import json

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

from app.security.errors import PublicError
from app.services.agent_prompts import (
    STAGE_AI_DOCUMENT_CHECKLIST_GUIDANCE,
    STAGE_AI_RETRY_CONCISE_SUFFIX,
    STAGE_AI_STANDARD_GUIDANCE_SUFFIX,
    STAGE_AI_SYSTEM_PROMPT_TEMPLATE,
)
from app.services.agent_prompts import (
    STAGE_AI_TASKS as STAGE_TASKS,
)
from app.services.intake_processing import DocumentProcessingError, ModelDisclosureDenied, azure_review_completion
from app.services.intake_view import public_processing_message, with_intake_views
from app.services.triage import with_triage_view
from app.services.workspace_store import run_engine


class ReviewPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    source_ids: list[str]


class StageReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    overview: ReviewPoint
    review_points: list[ReviewPoint]


def select_work(state: dict, stage: str, entity_id: str) -> dict:
    work = next((item for item in state["workItemsById"].values()
                 if item["stage"] == stage and item["entityId"] == entity_id
                 and item["status"] not in {"completed", "cancelled"}), None)
    if not work or not state["esrsById"].get(work["esrId"]) or state["esrsById"][work["esrId"]].get("workflowClosedAt"):
        raise PublicError(404, "Select an open work item for this stage.")
    return work


def stage_sources(state: dict, work: dict) -> list[dict]:
    stage, entity_id, esr_id = work["stage"], work["entityId"], work["esrId"]
    esr = state["esrsById"][esr_id]
    sources: list[dict] = []

    def add(label: str, record: dict, *fields: str) -> None:
        if len(sources) >= 14:
            return
        excerpt = record["text"][:1800] if fields == ("text",) else "\n".join(
            f"{key} · {json.dumps(record[key], ensure_ascii=False)}" for key in fields if key in record
        )[:1800]
        sources.append({"id": f"S{len(sources) + 1}", "label": label[:180], "excerpt": excerpt})

    def evidence(ids: list[str], contention_ids: list[str]) -> None:
        for doc_id in ids:
            doc = state["evidenceDocumentsById"].get(doc_id)
            if not doc or doc["esrId"] != esr_id:
                continue
            label = doc["title"]
            add(label, doc, "category", "pageCount", "classifiedPageCount", "unreadablePageCount",
                "classificationStatus")
            if doc.get("sections"):
                for sec in doc["sections"]:
                    sec_label = f"{doc['title']} · p. {sec['startPage']}: {sec['title']}"
                    add(sec_label, {
                        "title": sec["title"],
                        "category": sec["category"],
                        "page": sec["startPage"],
                        "summary": sec.get("summary", ""),
                        "status": sec.get("status", "indexed"),
                        "issues": ", ".join(sec.get("issues", [])) if sec.get("issues") else "none",
                    }, "title", "category", "page", "summary", "status", "issues")
            else:
                excerpts = [{"page": item["pageNumber"], "text": item["text"]} for item in doc.get("syntheticExcerpts", [])
                            if not contention_ids or item["contentionId"] in contention_ids]
                if not excerpts:
                    excerpts = (doc.get("processing") or {}).get("sources", [])
                for page in excerpts[:3]:
                    add(f'{label} · page {page["page"]}', page, "text")

    def contention_evidence(ids: list[str]) -> None:
        docs = dict.fromkeys(doc_id for key in ids for doc_id in state["contentionsById"].get(key, {}).get("evidenceDocumentIds", []))
        evidence(list(docs), ids)

    if stage == "Intake":
        view = with_intake_views(state)["intake"]["viewsByEsrId"][esr_id]
        add("Intake record", {
            "validation status": "Ready to validate" if view["canValidate"] else "Validation blocked",
            "validation blocker": view["blocker"],
            "open exceptions": view["openExceptions"],
        }, "validation status", "validation blocker", "open exceptions")
        for issue in state["intakeExceptionsById"].values():
            if issue["esrId"] == esr_id and issue["status"] != "resolved":
                add("Intake exception", {**issue, "detail": public_processing_message(issue["detail"])}, "title", "detail", "status")
        evidence(esr.get("evidenceDocumentIds", []), [])
        return sources

    add("Selected work item", work, "stage", "title", "status", "priority", "blockingReasons")
    if stage == "Medical Triage":
        contention = state["contentionsById"][entity_id]
        add("Selected contention", contention, "title", "status", "clarificationReason", "clarificationResponse")
        triage = with_triage_view(state)["triage"]
        row = next((row for row in triage["rows"] if row["contentionId"] == entity_id), None)
        if row:
            exam = next((exam for exam in triage["examChoices"] if exam["code"] == row["initialPlan"]["examCode"]), {})
            add("Triage plan and allowed pathways", {
                **row, "catalogExam": exam.get("title"), "allowedPathways": row["pathwaysByExam"].get(exam.get("code"), []),
            }, "initialPlan", "allowedPathways", "catalogExam", "readableEvidence", "awaitingResponse")
        contention_evidence([entity_id])
    elif stage == "Scheduling":
        view = run_engine({"action": "$stage-view", "args": [work["id"]], "state": state})
        if detail := view.get("detail"):
            for requirement in detail["requirements"]:
                add("Approved examination requirement", requirement, "examinationType", "requiredSpecialties",
                    "requiredCredentials", "permittedModalities", "selectedModality")
            add("Scheduling requirements and eligible options", {
                **detail, "eligibleProviders": len(detail["candidates"]),
                "eligibleSlots": sum(len(path["slots"]) for candidate in detail["candidates"] for path in candidate["pathways"]),
            }, "accessibilityNeeds", "examinerPreference", "contactChannels", "requiresMilitaryReference",
                "eligibleProviders", "eligibleSlots")
            if appointment := detail.get("appointment"):
                add("Selected appointment", appointment, "status", "startsAt", "modality", "localLogistics", "schedulingMethod")
            if confirmation := detail.get("confirmation"):
                add("Confirmation checks", confirmation, "reasons", "method")
                for attempt in confirmation["attempts"]:
                    add("Recorded outreach attempt", attempt, "attemptedAt", "channel", "outcome", "voicemail")
    elif stage in {"Clinical Evaluation", "Internal QA"}:
        review = state["qaReviewsById"].get(entity_id) if stage == "Internal QA" else None
        report_id = review["dbqId"] if review else entity_id
        report = state["dbqsById"].get(report_id)
        if report and report["esrId"] == esr_id:
            add("Report status", report, "formType", "formVersion", "status", "validationErrors", "localReviewState", "signedVersionId")
            exam = state["examinationsById"].get(report["examinationId"], {})
            for order_id in exam.get("diagnosticOrderIds", []):
                order = state["diagnosticOrdersById"].get(order_id, {})
                if order.get("esrId") == esr_id:
                    add("Diagnostic order", order, "orderType", "status", "required", "exception")
                    for result_id in order.get("resultIds", []):
                        result = state["diagnosticResultsById"].get(result_id, {})
                        if result.get("orderId") == order_id and result.get("reportedFlag"):
                            add("Diagnostic source designation", result, "sourceReference", "reportedFlag", "reviewedAt")
            if review:
                version = state["dbqVersionsById"].get(review["versionId"], {})
                add("QA checks for selected version", review, "versionId", "checks")
                if version.get("dbqId") == report_id and report.get("signedVersionId") == review["versionId"]:
                    for field, value in version.get("values", {}).items():
                        add(f"Signed report field · {field}", {"value": value}, "value")
                for finding_id in review.get("findingIds", []):
                    finding = state["qaFindingsById"].get(finding_id, {})
                    if finding.get("dbqId") == report_id:
                        add("QA finding", finding, "title", "severity", "status", "sectionReference")
            else:
                add("Documented report sections", {"sections": [key for key, value in report.get("values", {}).items() if value]}, "sections")
            contention_evidence(report.get("contentionIds", []))
    elif stage == "VA Delivery & Review":
        pack = state["resultsPackagesById"].get(entity_id, {})
        add("Selected results package", pack, "versionNumber", "validationStatus", "preparationStatus",
            "blockingReasons", "externalState", "simulatedResponse", "qaApprovalIds")
        for key in esr["contentionIds"]:
            add("Contention disposition", state["contentionsById"].get(key, {}), "title", "simulatedDisposition")
        events = sorted((item for item in state["deliveryEventsById"].values() if item["packageId"] == entity_id),
                        key=lambda item: item["recordedAt"], reverse=True)
        completed_tasks = {item.get("relatedEventId") for item in events if item["eventType"] == "reconciliation-task-completed"}
        pending_tasks = [item for item in events if item["eventType"] == "reconciliation-task-created"
                         and item["id"] not in completed_tasks]
        add("Reconciliation tasks", {"pendingCount": len(pending_tasks),
            "pendingTasks": [item["details"] for item in pending_tasks[:4]]}, "pendingCount", "pendingTasks")
        for appointment in state["appointmentsById"].values():
            if appointment["esrId"] == esr_id and appointment.get("localLogistics"):
                add("Recorded appointment travel", appointment, "status", "localLogistics")
        for event in events[:4]:
            add("Delivery event", event, "eventType", "recordedAt", "details", "externalState")
    return sources


def local_intake_review(state: dict, work: dict) -> dict:
    """Build the Intake checklist from workflow metadata without a model or source text."""
    esr_id = work["esrId"]
    case = state["esrsById"][esr_id]
    docs = state["evidenceDocumentsById"]
    available = sum(
        key in docs and docs[key].get("esrId") == esr_id
        for key in set(case.get("evidenceDocumentIds") or [])
    )
    view = with_intake_views(state)["intake"]["viewsByEsrId"][esr_id]
    blocker = view["blocker"]
    readiness = "Intake is ready for staff validation." if view["canValidate"] else (
        f"Intake validation is blocked. {public_processing_message(blocker)}"
    )
    references = [{
        "id": "S1", "label": "Intake readiness",
        "excerpt": f"Documents on record: {available}\n{readiness}",
    }]
    return {
        "overview": {"text": f"{available} linked source documents on record.", "source_ids": ["S1"]},
        "review_points": [
            {"text": readiness, "source_ids": ["S1"]},
            {"text": "Check the document classifications and unresolved exceptions before handoff.",
             "source_ids": ["S1"]},
        ],
        "mode": "deterministic-only", "sources": references, "revision": state["revision"],
    }


def local_stage_review(state: dict, work: dict) -> dict:
    """Summarize authorized workflow metadata without sending report text to a model."""
    stage = work["stage"]
    if stage == "Intake":
        return local_intake_review(state, work)

    entity = work["entityId"]
    status = work.get("status", "queued")
    blocking_count = len(work.get("blockingReasons") or [])
    checks = {
        "Medical Triage": "Confirm that the selected examination plan matches the contention and linked evidence.",
        "Scheduling": "Check appointment eligibility, outreach, and confirmation before booking.",
        "Clinical Evaluation": "Review required form fields, encounter status, and diagnostic results before sign-off.",
        "Internal QA": "Review current rule checks and unresolved findings before recording an independent decision.",
        "VA Delivery & Review": "Confirm current package approvals and resolve outstanding reconciliation tasks.",
    }
    summary = f"Work item status: {status.replace('-', ' ')}. Blockers recorded: {blocking_count}."
    detail = ""
    if stage == "Internal QA":
        record = state["qaReviewsById"].get(entity) or {}
        detail = f" Rule checks recorded: {len(record.get('checks') or [])}."
    elif stage == "Clinical Evaluation":
        record = state["dbqsById"].get(entity) or {}
        detail = f" Form validation issues: {len(record.get('validationErrors') or [])}."
    elif stage == "VA Delivery & Review":
        record = state["resultsPackagesById"].get(entity) or {}
        detail = f" Package blockers: {len(record.get('blockingReasons') or [])}."
    summary += detail
    return {
        "overview": {"text": summary, "source_ids": ["S1"]},
        "review_points": [{"text": checks[stage], "source_ids": []}],
        "sources": [{"id": "S1", "label": f"{stage} work item", "excerpt": summary}],
        "mode": "deterministic-only",
        "revision": state["revision"],
    }


def generate_stage_review(state: dict, stage: str, entity_id: str, *,
                          document_checklist: bool = False, allow_local_fallback: bool = False) -> dict:
    sources = stage_sources(state, select_work(state, stage, entity_id))
    references = {source["id"]: source for source in sources}
    if document_checklist:
        guidance = STAGE_AI_DOCUMENT_CHECKLIST_GUIDANCE
    else:
        guidance = f"{STAGE_TASKS[stage]} {STAGE_AI_STANDARD_GUIDANCE_SUFFIX}"
    prompt = STAGE_AI_SYSTEM_PROMPT_TEMPLATE.format(stage=stage, guidance=guidance)
    schema = StageReview.model_json_schema()
    schema["$defs"]["ReviewPoint"]["properties"]["source_ids"]["items"]["enum"] = list(references)
    model_sources = [{key: source[key] for key in ("id", "label", "excerpt")} for source in sources]

    def request_review(instructions: str) -> StageReview:
        result = StageReview.model_validate_json(azure_review_completion("stage_review", schema, instructions, model_sources))
        points = [result.overview, *result.review_points]
        if (document_checklist and len(points) != 3) or len(points) > 4 or any(
            not point.text.strip() or len(point.text) > 600 or not point.source_ids
            or not set(point.source_ids).issubset(references) for point in points
        ):
            raise ValueError("Invalid review or citation.")
        for point in points:
            point.source_ids = list(dict.fromkeys(point.source_ids))
        return result

    try:
        try:
            review = request_review(prompt)
        except ValueError:
            review = request_review(prompt + STAGE_AI_RETRY_CONCISE_SUFFIX)
    except ModelDisclosureDenied as exc:
        from app.security.errors import SecurityRejection

        raise SecurityRejection(
            422, "ai_review_blocked", "AI review was blocked. Review the authorized evidence manually."
        ) from exc
    except (DocumentProcessingError, HTTPException) as exc:
        if document_checklist and references:
            return local_intake_review(state, select_work(state, stage, entity_id))
        if allow_local_fallback and references:
            return local_stage_review(state, select_work(state, stage, entity_id))
        raise PublicError(502, "AI review is unavailable. Continue with manual review.") from exc
    except ValueError as exc:
        detail = ("The AI review did not return three cited checklist points. Run the review again."
                  if document_checklist else "The AI review contained invalid or missing citations.")
        raise HTTPException(502, detail) from exc
    used = dict.fromkeys(key for point in [review.overview, *review.review_points] for key in point.source_ids)
    return {**review.model_dump(), "mode": "model-advisory", "sources": [references[key] for key in used],
            "revision": state["revision"]}
