from contextlib import contextmanager

from sqlalchemy.orm import Session

from app.core.security import CurrentUser
from app.security.authorization import require_case_access, revalidate_staff_access
from app.security.documents.storage import InspectedDocument, require_case_evidence
from app.security.documents.scanner import ScanStatus
from app.security.errors import SecurityRejection
from app.security.privacy_model import model_privacy_scope, model_case_allowed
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
    db: Session, actor: CurrentUser, state: dict, esr_id: str, *,
    upload: InspectedDocument | None = None,
):
    from app.services.intake_processing import model_disclosure_check

    bind = db.get_bind()
    initial = _case_versions(state, esr_id)

    def current() -> bool:
        if upload is not None and upload.scan.status != ScanStatus.CLEAN:
            return False
        if actor.role != "staff" or not {"ai:review", "privacy:model:disclose"} <= actor.permissions:
            return False
        try:
            with Session(bind) as fresh:
                latest = get_state(fresh, initialize=False)
                if not model_case_allowed(latest, esr_id):
                    return False
                if _case_versions(latest, esr_id) != initial:
                    return False
                evidence_scope(fresh, latest, esr_id, lambda case: revalidate_staff_access(
                    fresh, actor, latest, {case},
                ), disclosure=True)
                return True
        except SecurityRejection:
            return False

    token = model_disclosure_check.set(current)
    try:
        with model_privacy_scope(actor.user_id, state):
            yield
    finally:
        model_disclosure_check.reset(token)


def _case_versions(state, esr_id) -> tuple:
    records = []
    visited = set()
    while esr_id and esr_id not in visited and len(visited) < 8:
        visited.add(esr_id)
        esr = (state.get("esrsById") or {}).get(esr_id) or {}
        docs = state.get("evidenceDocumentsById") or {}
        records.append((esr_id, {
            doc_id: docs.get(doc_id) for doc_id in esr.get("evidenceDocumentIds") or []
        }))
        for key in ("dbqsById", "diagnosticResultsById"):
            records.append({
                item_id: item.get("uploadedDbqDocument") or item.get("uploadedDocument")
                for item_id, item in (state.get(key) or {}).items()
                if item.get("esrId") == esr_id
            })
        esr_id = esr.get("linkedOriginalEsrId") or (esr.get("reworkDetails") or {}).get("originalEsrId")
    return tuple(records)
