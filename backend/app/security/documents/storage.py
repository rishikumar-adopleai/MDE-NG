from dataclasses import dataclass
from hashlib import sha256
from pathlib import PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import CaseOrganization, DocumentOriginal, OutboxJob
from app.security.documents.policy import (
    MAX_FILE_BYTES,
    intake_file_limit,
    POLICY_VERSION,
    decode_upload_base64,
    reject,
    safe_filename,
)
from app.security.documents.scanner import ScanResult, ScanStatus, inspect_document
from app.security.errors import SecurityRejection


@dataclass(frozen=True)
class InspectedDocument:
    filename: str
    content: bytes
    extension: str
    scan: ScanResult
    synthetic_only: bool = False
    intake: bool = False


def inspect_original(filename, content, declared=None, *, synthetic, **policy) -> InspectedDocument:
    filename = safe_filename(filename)
    extension, result = inspect_document(filename, content, declared, synthetic=synthetic, **policy)
    return InspectedDocument(filename, content, extension, result, synthetic_only=synthetic, intake=policy.get("intake", False))


def store_original(
    db: Session, document: InspectedDocument, document_id: str, esr_id: str, actor: str,
    *, resource_id: str | None = None, previous_id: str | None = None,
) -> dict:
    org = db.get(CaseOrganization, esr_id)
    if org is None:
        reject("document_case_scope", "Document case authorization is unavailable.", 409)
    digest = sha256(document.content).hexdigest()
    version = POLICY_VERSION + "-intake" if document.intake else POLICY_VERSION
    db.add(DocumentOriginal(
        document_id=document_id, esr_id=esr_id, organization_id=org.organization_id,
        uploaded_by=actor, display_filename=document.filename, file_format=document.extension,
        size=len(document.content), sha256=digest, scan_status=document.scan.status,
        scanner_engine=document.scan.engine, scanner_signatures=document.scan.signatures,
        policy_version=version, content=document.content,
    ))
    return {
        "status": document.scan.status, "policyVersion": version, "originalId": document_id,
        "syntheticOnly": document.synthetic_only,
        **({"resourceId": resource_id} if resource_id else {}),
        **({"previousOriginalId": previous_id} if previous_id else {}),
    }


def verified_original(
    db: Session, document_id: str, esr_id: str, expected_hash: str,
    *, doc: dict | None = None, disclosure: bool = False, require_approval: bool = True,
) -> DocumentOriginal:
    original = db.scalar(select(DocumentOriginal).where(
        DocumentOriginal.document_id == document_id, DocumentOriginal.esr_id == esr_id,
    ).execution_options(populate_existing=True))
    if original is None:
        reject("document_original_missing", "The document original is unavailable.", 404)
    org = db.get(CaseOrganization, esr_id, populate_existing=True)
    if org is None or original.organization_id != org.organization_id or (
        doc is not None and (
            doc.get("id") != document_id or doc.get("esrId") != esr_id
            or (doc.get("security") or {}).get("originalId") != document_id
            or (doc.get("security") or {}).get("status") != original.scan_status
            or doc.get("sourceHash") != expected_hash
        )
    ):
        reject("document_scope", "The document original is unavailable.", 404)
    synthetic = (
        settings.app_env == "dev" and settings.document_scanner == "synthetic"
        and not disclosure and original.scan_status == ScanStatus.SYNTHETIC
    )
    if disclosure and doc is not None and (doc.get("security") or {}).get("syntheticOnly"):
        reject("document_unapproved", "Test evidence remains local to this workspace.", 409)
    if require_approval and (
        original.policy_version not in {POLICY_VERSION, POLICY_VERSION + "-intake"}
        or (original.scan_status != ScanStatus.CLEAN and not synthetic)
    ):
        reject("document_unapproved", "The evidence has not passed the required document inspection.", 409)
    size_limit = MAX_FILE_BYTES
    if original.policy_version == POLICY_VERSION + "-intake":
        size_limit = intake_file_limit(original.file_format)
    if not 0 < original.size <= size_limit or original.size != len(original.content) or (
        sha256(original.content).hexdigest() != original.sha256 or original.sha256 != expected_hash
    ):
        reject("document_integrity", "The evidence original failed its integrity check.", 409)
    return original


def legacy_synthetic_allowed() -> bool:
    # Only available in the explicitly configured local fixture workspace.
    return settings.app_env == "dev" and settings.document_legacy_synthetic


def require_case_evidence(
    db: Session, state: dict, esr_id: str, *,
    disclosure: bool = False, linked_owners: frozenset[str] = frozenset(),
) -> dict[str, str]:
    esr = (state.get("esrsById") or {}).get(esr_id) or {}
    documents = state.get("evidenceDocumentsById") or {}
    verified: dict[str, str] = {}
    document_ids = set(esr.get("evidenceDocumentIds") or ())
    for contention_id in esr.get("contentionIds") or ():
        contention = (state.get("contentionsById") or {}).get(contention_id) or {}
        if contention and contention.get("esrId") not in {None, esr_id}:
            reject("document_relationship", "An evidence reference is unavailable for this case.", 409)
        document_ids.update(contention.get("evidenceDocumentIds") or ())
    for fact in (state.get("clinicalFactsById") or {}).values():
        if fact.get("esrId") == esr_id:
            source_id = fact.get("documentId") or fact.get("sourceDocumentId")
            if source_id:
                document_ids.add(source_id)
    for document_id in sorted(document_ids):
        doc = documents.get(document_id)
        owner = (doc or {}).get("esrId")
        if not doc or (owner != esr_id and owner not in linked_owners):
            reject("document_relationship", "An evidence reference is unavailable for this case.", 409)
        if disclosure and doc.get("aiContentStatus") == "human-review-required":
            reject("ai_suspicious_evidence", "Document text requires staff review before model processing.", 409)
        if (
            not doc.get("security") and not disclosure and legacy_synthetic_allowed()
            and not db.scalar(select(DocumentOriginal.document_id).where(
                DocumentOriginal.document_id == document_id
            ))
        ):
            continue
        original = verified_original(db, document_id, owner, str(doc.get("sourceHash") or ""),
                                     doc=doc, disclosure=disclosure)
        verified[document_id] = original.sha256
    for key in ("dbqsById", "dbqVersionsById", "diagnosticResultsById"):
        for item in (state.get(key) or {}).values():
            owner = item.get("esrId")
            if key == "dbqVersionsById":
                owner = ((state.get("dbqsById") or {}).get(item.get("dbqId")) or {}).get("esrId")
            if owner != esr_id:
                continue
            attachment = item.get("uploadedDbqDocument") or item.get("uploadedDocument")
            if attachment:
                if disclosure and attachment.get("syntheticOnly"):
                    reject("document_unapproved", "Test evidence remains local to this workspace.", 409)
                original_id = attachment.get("originalId")
                if not original_id and not disclosure and legacy_synthetic_allowed():
                    continue
                resource_id = item.get("dbqId") if key == "dbqVersionsById" else item.get("id")
                if attachment.get("resourceId") != resource_id:
                    reject("document_scope", "The document original is unavailable.", 404)
                original = verified_original(
                    db, str(original_id or ""), esr_id, str(attachment.get("sha256") or ""),
                    disclosure=disclosure,
                )
                verified[original.document_id] = original.sha256
    return verified


def old_job_contents(job: OutboxJob, expected_hash: str) -> tuple[str, bytes]:
    payload = job.payload or {}
    filename = safe_filename(str(payload.get("filename") or ""))
    if "content" in payload:
        content = decode_upload_base64(payload["content"])
    elif isinstance(payload.get("xml"), str) and PurePosixPath(filename).suffix.lower() == ".xml":
        content = payload["xml"].encode("utf-8")
    else:
        reject("document_original_missing", "The legacy document original is unavailable.", 404)
    if sha256(content).hexdigest() != expected_hash:
        reject("document_integrity", "The legacy document original failed its integrity check.", 409)
    return filename, content


def restrict_evidence_projection(db: Session, projected: dict) -> None:
    blocked_cases = set()
    evidence = projected.get("evidenceDocumentsById") or {}
    for document_id, doc in evidence.items():
        esr_id = str(doc.get("esrId") or "")
        if not doc.get("security") and legacy_synthetic_allowed() and not db.scalar(
            select(DocumentOriginal.document_id).where(DocumentOriginal.document_id == document_id)
        ):
            doc["security"] = {"status": "legacy-synthetic"}
            continue
        try:
            verified_original(db, document_id, esr_id, str(doc.get("sourceHash") or ""), doc=doc)
        except SecurityRejection as exc:
            blocked_cases.add(esr_id)
            evidence[document_id] = {
                key: doc[key] for key in (
                    "id", "esrId", "title", "sourceReference", "category", "classificationStatus",
                    "version", "createdAt", "updatedAt", "contentionIds", "administrativeOnly",
                ) if key in doc
            }
            evidence[document_id].update(
                pageCount=0, classifiedPageCount=0, unreadablePageCount=0,
                security={"status": "unavailable"},
            )
            if exc.reason == "document_integrity":
                from logging import getLogger

                getLogger("mde_ng.document_security").warning("Document integrity validation failed.")
    if blocked_cases:
        # Rework may include verified evidence from its visible original ESR.
        for _ in range(8):
            linked = {
                esr_id for esr_id, esr in (projected.get("esrsById") or {}).items()
                if esr.get("linkedOriginalEsrId") in blocked_cases
                or (esr.get("reworkDetails") or {}).get("originalEsrId") in blocked_cases
            }
            if linked <= blocked_cases:
                break
            blocked_cases.update(linked)
        for key in ("clinicalFactsById", "triageDossiersByEsrId", "aiInsightsById"):
            if key in projected:
                projected[key] = {
                    item_id: item for item_id, item in projected[key].items()
                    if item.get("esrId", item_id) not in blocked_cases
                }
        for key, fields in {
            "dbqsById": ("draftMedicalReview", "validationAlerts"),
            "qaReviewsById": ("aiAudit", "evidenceCoverage"),
        }.items():
            for item in (projected.get(key) or {}).values():
                if item.get("esrId") in blocked_cases:
                    for field in fields:
                        item.pop(field, None)
        if "qaFindingsById" in projected:
            projected["qaFindingsById"] = {
                finding_id: finding for finding_id, finding in projected["qaFindingsById"].items()
                if finding.get("esrId") not in blocked_cases or finding.get("origin") != "ai-audit"
            }
