from contextlib import contextmanager
from hashlib import sha256
import json

from sqlalchemy.orm import Session

from app.core.security import CurrentUser
from app.models import CaseOrganization
from app.security.ai.policy import COMMON_PERMISSIONS, OPERATIONS
from app.security.ai.runtime import execution_scope
from app.security.authorization import require_case_access, revalidate_staff_access
from app.security.documents.storage import InspectedDocument, require_case_evidence
from app.security.documents.scanner import ScanStatus
from app.security.errors import SecurityRejection
from app.security.privacy_model import (
    model_case_allowed,
    model_privacy_scope,
    practice_triage_summary_allowed,
)
from app.services.workspace_store import get_state


def evidence_scope(db: Session, state: dict, esr_id: str, check_access, *, disclosure=False) -> dict[str, str]:
    lineage = []
    current_id = esr_id
    while current_id:
        if current_id in lineage or len(lineage) >= 8:
            raise SecurityRejection(409, "document_relationship", "An evidence reference is unavailable.")
        lineage.append(current_id)
        check_access(current_id)
        esr = (state.get("esrsById") or {}).get(current_id) or {}
        details = esr.get("reworkDetails") or {}
        current_id = esr.get("linkedOriginalEsrId") or details.get("originalEsrId")
    verified = {}
    for index, current_id in enumerate(lineage):
        verified.update(require_case_evidence(
            db, state, current_id, disclosure=disclosure,
            linked_owners=frozenset(lineage[index+1:]),
        ))
    return verified


def verify_staff_evidence(db: Session, actor: CurrentUser, state: dict, esr_id: str, *, disclosure=False):
    return evidence_scope(db, state, esr_id, lambda case: require_case_access(db, actor, case, state),
                          disclosure=disclosure)


@contextmanager
def model_evidence_scope(
    db: Session, actor: CurrentUser, state: dict, esr_id: str, operation: str, *,
    upload: InspectedDocument | None = None,
    permission: str | None = None,
):
    bind = db.get_bind()
    initial = evidence_context_version(state, esr_id)
    with Session(bind) as fresh:
        org = fresh.get(CaseOrganization, esr_id)
        organization = org.organization_id if org else None
    required = COMMON_PERMISSIONS | {OPERATIONS[operation].permission or permission}

    def current() -> bool:
        if upload is not None and (upload.synthetic_only or upload.scan.status != ScanStatus.CLEAN):
            return False
        if actor.role != "staff" or not required <= actor.permissions:
            return False
        try:
            with Session(bind) as fresh:
                latest = get_state(fresh, initialize=False)
                latest_org = fresh.get(CaseOrganization, esr_id)
                if latest_org is None or latest_org.organization_id != organization:
                    return False
                practice_only = operation == "triage.summarize_practice"
                case = (latest.get("esrsById") or {}).get(esr_id) or {}
                if practice_only and not practice_triage_summary_allowed(case):
                    return False
                if not practice_only and not model_case_allowed(latest, esr_id):
                    return False
                if evidence_context_version(latest, esr_id) != initial:
                    return False
                evidence_scope(fresh, latest, esr_id, lambda case: revalidate_staff_access(
                    fresh, actor, latest, {case},
                ), disclosure=not practice_only)
                return True
        except SecurityRejection:
            return False

    with execution_scope(
        operation, actor=actor.user_id, role=actor.role, esr_id=esr_id,
        organization=organization, evidence_version=initial, authorized=current, permission=permission,
    ) as execution, model_privacy_scope(actor.user_id, state):
        yield execution


def evidence_context_version(state: dict, esr_id: str) -> str:
    return sha256(json.dumps(_case_versions(state, esr_id), sort_keys=True).encode()).hexdigest()


def _case_versions(state, esr_id) -> tuple:
    records = []
    visited = set()
    while esr_id and esr_id not in visited and len(visited) < 8:
        visited.add(esr_id)
        esr = (state.get("esrsById") or {}).get(esr_id) or {}
        records.append({
            key: esr.get(key) for key in ("veteranId", "contentionIds", "intakeStatus", "workflowClosedAt")
        })
        docs = state.get("evidenceDocumentsById") or {}
        contentions = state.get("contentionsById") or {}
        ids = set(esr.get("evidenceDocumentIds") or [])
        for cid in esr.get("contentionIds") or []:
            ids.update((contentions.get(cid) or {}).get("evidenceDocumentIds") or [])
        for fact in (state.get("clinicalFactsById") or {}).values():
            if fact.get("esrId") == esr_id:
                source = fact.get("documentId") or fact.get("sourceDocumentId")
                if source:
                    ids.add(source)
        records.append((esr_id, {
            doc_id: docs.get(doc_id) for doc_id in ids
        }))
        records.append({
            key: {item_id: item for item_id, item in (state.get(key) or {}).items()
                  if item.get("esrId") == esr_id}
            for key in ("contentionsById", "examinationsById", "appointmentsById", "diagnosticOrdersById")
        })
        for key in ("dbqsById", "diagnosticResultsById"):
            records.append({
                item_id: item
                for item_id, item in (state.get(key) or {}).items()
                if item.get("esrId") == esr_id
            })
        esr_id = esr.get("linkedOriginalEsrId") or (esr.get("reworkDetails") or {}).get("originalEsrId")
    return tuple(records)
