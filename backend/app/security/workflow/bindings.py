"""Server-owned provenance and integrity records for clinical workflow revisions."""

import hashlib
import json

from app.security.errors import PublicError, SecurityRejection

POLICY = "clinical-binding-v1"


def digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _fields(item: dict, names: str) -> dict:
    return {name: item.get(name) for name in names.split()}


def _get(state: dict, collection: str, key: str | None) -> dict:
    return (state.get(collection) or {}).get(key) or {}


def clinical_context(state: dict, dbq: dict, version: dict, manifest: dict) -> dict:
    esr_id = dbq.get("esrId")
    exam = _get(state, "examinationsById", dbq.get("examinationId") or dbq.get("examId"))
    if (
        not exam
        or exam.get("esrId") != esr_id
        or dbq["id"] not in (exam.get("requiredDbqIds") or [])
        or version.get("dbqId") != dbq["id"]
        or dbq.get("formVersion") != version.get("formVersion")
        or version.get("values") != dbq.get("values")
    ):
        raise SecurityRejection(
            409,
            "workflow_revision_mismatch",
            "The report and its examination or revision do not match.",
        )
    requirements = {}
    for key in sorted(
        set(
            exam.get("requirementIds")
            or ([exam["requirementId"]] if exam.get("requirementId") else [])
        )
    ):
        req = _get(state, "examinationRequirementsById", key)
        if req.get("esrId") != esr_id or req.get("status") in {
            "cancelled",
            "superseded-by-evidence-revision",
        }:
            raise PublicError(409, "The approved examination requirement has changed.")
        requirements[key] = _fields(
            req,
            "examinationType selectedModality contentionIds approvedEvidenceDigest sourceDigest",
        )
    contentions = {}
    evidence_ids = set()
    for key in sorted(set(dbq.get("contentionIds") or [])):
        contention = _get(state, "contentionsById", key)
        if contention.get("esrId") != esr_id:
            raise PublicError(409, "The report references a contention outside its case.")
        contentions[key] = _fields(contention, "title evidenceDocumentIds")
        evidence_ids.update(contention.get("evidenceDocumentIds") or [])
    if not evidence_ids:
        evidence_ids.update(_get(state, "esrsById", esr_id).get("evidenceDocumentIds") or [])
    documents = {
        key: _fields(_get(state, "evidenceDocumentsById", key), "sourceHash security")
        for key in sorted(evidence_ids)
    }
    report_attachment = dbq.get("uploadedDbqDocument")
    if report_attachment and report_attachment.get("originalId"):
        evidence_ids.add(report_attachment["originalId"])
    diagnostics = {}
    for key in sorted(set(exam.get("diagnosticOrderIds") or [])):
        order = _get(state, "diagnosticOrdersById", key)
        if order.get("esrId") != esr_id or order.get("examinationId") != exam.get("id"):
            raise PublicError(409, "The report diagnostic order does not match its examination.")
        results = {}
        for result_id in sorted(set(order.get("resultIds") or [])):
            result = _get(state, "diagnosticResultsById", result_id)
            if result.get("orderId") != key or result.get("esrId") != esr_id:
                raise PublicError(409, "The report diagnostic result does not match its order.")
            results[result_id] = _fields(
                result, "summary sourceReference reportedFlag uploadedDocument"
            )
            attachment = result.get("uploadedDocument") or {}
            if attachment.get("originalId"):
                evidence_ids.add(attachment["originalId"])
        diagnostics[key] = {
            "order": _fields(order, "testName required status exception"),
            "results": results,
        }
    encounters = {}
    for key in sorted(set(exam.get("appointmentIds") or [])):
        record = _get(state, "appointmentsById", key)
        if not record or record.get("esrId") != esr_id:
            raise PublicError(409, "The report encounter does not match its examination.")
        encounters[key] = _fields(
            record, "status startsAt endsAt examinerId encounterNote encounterAt"
        )
    return {
        "policy": POLICY,
        "esr": esr_id,
        "report": _fields(dbq, "id formType formVersion catalogReference uploadedDbqDocument"),
        "revision": _fields(version, "id version versionNumber formVersion values"),
        "exam": _fields(exam, "id examinerId"),
        "requirements": requirements,
        "contentions": contentions,
        "diagnostics": diagnostics,
        "encounters": encounters,
        "documents": documents,
        "verifiedOriginals": {key: manifest[key] for key in evidence_ids if key in manifest},
    }


def sign_context(state: dict, dbq_id: str, attestation: dict, manifest: dict) -> tuple[dict, dict]:
    dbq = _get(state, "dbqsById", dbq_id)
    version = _get(state, "dbqVersionsById", dbq.get("currentVersionId"))
    if (
        not version
        or attestation.get("confirmed") is not True
        or version.get("id") != attestation["versionId"]
        or version.get("version") != attestation["draftRevision"]
        or version.get("clinicalAttestation")
        or dbq.get("signedVersionId") == version.get("id")
        or dbq.get("reworkSourceVersionId")
        and len(dbq.get("versionIds") or []) == 1
    ):
        raise PublicError(409, "Attest to the exact persisted report revision.")
    context = clinical_context(state, dbq, version, manifest)
    required = (
        {"opinionQuestion", "rationale"}
        if "opinion" in dbq.get("formType", "").lower()
        else {
            "history",
            "findings",
            "rationale",
        }
    )
    if dbq.get("formVersion") == "synthetic-v2":
        required.add("recordsReviewed")
        if "findings" in required:
            required.update({"diagnosisOutcome", "diagnosisDetails"})
    values = version.get("values") or {}
    if any(not str(values.get(key) or "").strip() for key in required):
        raise PublicError(422, "Complete the required fields for the assigned DBQ form.")
    if "diagnosisOutcome" in required and values["diagnosisOutcome"] not in {
        "Established",
        "Could not be established",
    }:
        raise PublicError(422, "Select a valid diagnosis outcome.")
    eligible = (
        {"completed"}
        if dbq.get("formVersion") == "synthetic-v2"
        else {"confirmed-locally", "completed"}
    )
    if not any(item.get("status") in eligible for item in context["encounters"].values()):
        raise PublicError(409, "Record the required encounter before clinical sign-off.")
    if any(
        item["order"]["required"]
        and item["order"]["status"] != "reviewed"
        and not (item["order"].get("exception") or {}).get("note")
        for item in context["diagnostics"].values()
    ):
        raise PublicError(409, "Review the required diagnostics before clinical sign-off.")
    return version, context


def record_attestation(
    state: dict, dbq_id: str, version: dict, context: dict, actor: str, now: str
) -> None:
    dbq = state["dbqsById"][dbq_id]
    stored = state["dbqVersionsById"][version["id"]]
    if (
        dbq.get("currentVersionId") != version["id"]
        or dbq.get("signedVersionId") != version["id"]
        or dbq.get("status") != "ready-for-qa"
        or stored != version
        or not any(
            r.get("dbqId") == dbq_id
            and r.get("esrId") == dbq.get("esrId")
            and r.get("versionId") == version["id"]
            and r.get("status") == "queued"
            for r in state.get("qaReviewsById", {}).values()
        )
    ):
        raise PublicError(409, "The clinical sign-off did not produce a valid QA handoff.")
    examiner = context["exam"]["examinerId"]
    local = dbq.get("localAttestation") or {}
    if (
        local.get("staffActorId") != actor
        or local.get("examinerId") != examiner
        or local.get("versionId") != version["id"]
    ):
        raise PublicError(409, "The clinical sign-off did not match the verified examiner.")
    stored["clinicalAttestation"] = {
        "policy": POLICY,
        "actorId": actor,
        "examinerId": examiner,
        "recordedAt": now,
        "revisionId": version["id"],
        "evidenceBinding": digest(context),
    }


def verify_attestation(state: dict, dbq: dict, manifest: dict) -> None:
    version = _get(state, "dbqVersionsById", dbq.get("signedVersionId"))
    attestation = version.get("clinicalAttestation")
    if not attestation:
        # A linked review copy is an unsigned QA reference, including old copies
        # created by the assessor with an inherited examiner sign-off.
        esr = _get(state, "esrsById", dbq.get("esrId"))
        if (
            dbq.get("reworkSourceVersionId")
            and len(dbq.get("versionIds") or []) == 1
            or esr.get("esrType") == "rework"
            and version.get("id") == f"{dbq.get('id')}-v2"
            and version.get("createdFor") == "correction-resubmission"
        ):
            raise PublicError(409, "Linked rework requires a new clinician attestation.")
        return  # Legacy records still pass the existing QA and delivery policy.
    context = clinical_context(state, dbq, version, manifest)
    if (
        attestation.get("policy") != POLICY
        or attestation.get("revisionId") != dbq.get("currentVersionId")
        or attestation.get("examinerId") != context["exam"]["examinerId"]
        or attestation.get("evidenceBinding") != digest(context)
    ):
        raise SecurityRejection(
            409,
            "workflow_stale_approval",
            "Evidence changed after clinical sign-off. Request a correction for this revision.",
        )


def stamp_draft(before: dict, after: dict, dbq_id: str, actor: str, source: str) -> None:
    old = before["dbqsById"][dbq_id]
    dbq = after["dbqsById"][dbq_id]
    version_id = dbq.get("currentVersionId")
    prior = _get(before, "dbqVersionsById", version_id)
    version = _get(after, "dbqVersionsById", version_id)
    if not version or version.get("dbqId") != dbq_id or version == prior:
        raise PublicError(409, "The draft revision could not be saved.")
    if not prior:
        version["authoredBy"] = actor
        version["parentVersionId"] = old.get("currentVersionId")
    version["provenance"] = {
        "kind": source,
        "actorId": actor,
        "recordedAt": after.get("updatedAt"),
    }


def qa_subject(state: dict, review: dict, finding: dict | None = None) -> dict:
    dbq = _get(state, "dbqsById", review.get("dbqId"))
    version = _get(state, "dbqVersionsById", review.get("versionId"))
    if (
        not dbq
        or dbq.get("esrId") != review.get("esrId")
        or version.get("dbqId") != dbq["id"]
        or version.get("id") != dbq.get("currentVersionId")
    ):
        raise PublicError(409, "The review no longer matches the current report revision.")
    if finding is not None and (
        finding.get("qaReviewId") != review["id"]
        or finding.get("dbqId") != dbq["id"]
        or finding.get("esrId") != dbq["esrId"]
    ):
        raise PublicError(409, "The finding does not match this review.")
    return dbq
