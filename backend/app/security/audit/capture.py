from hashlib import sha256

from app.models import CaseOrganization
from app.security.audit.schema import new_event, reference
from app.security.audit.storage import append_workspace, canonical


def capture(db, user, event_type: str, operation: str, *, esr=None, **fields):
    if esr and "organization" not in fields:
        owner = db.get(CaseOrganization, esr)
        if owner:
            fields["organization"] = owner.organization_id
    return append_workspace(
        db,
        new_event(
            event_type,
            operation,
            actor=user.user_id,
            role=user.role,
            primary_role="admin" if user.workspace_modes else user.role,
            esr=esr,
            **fields,
        ),
    )


def projection_case_ids(state: dict) -> set[str]:
    case_ids = set(state.get("esrsById", {}))
    for portal in ("claimantView", "vaView"):
        case_ids.update(
            case["id"] for case in (state.get(portal) or {}).get("examinations", [])
            if isinstance(case.get("id"), str)
        )
    return case_ids


def capture_prepared(
    db, user, operation: str, *, esr=None, resource=None, state=None, export=False,
):
    scope = {}
    if state is not None:
        case_refs = sorted(reference("esr", key) for key in projection_case_ids(state))
        scope.update(
            count=len(case_refs),
            scope_digest=sha256(canonical(case_refs).encode("ascii")).hexdigest(),
            revision=state.get("revision"),
        )
    return capture(
        db,
        user,
        "privacy.export_prepared" if export else "privacy.response_prepared",
        operation,
        esr=esr,
        resource=resource,
        **scope,
    )


def prepared(db, user, operation: str, *, esr=None, resource=None, state=None, export=False):
    capture_prepared(db, user, operation, esr=esr, resource=resource, state=state, export=export)
    db.commit()


def worker_event(db, operation: str, job_id: str, payload: dict, *, status=None):
    actor = payload.get("authorizedActor")
    esr = payload.get("esrId")
    owner = db.get(CaseOrganization, esr) if esr else None
    return append_workspace(
        db,
        new_event(
            "worker.job",
            operation,
            worker=True,
            actor=actor,
            role="staff" if actor else None,
            esr=esr,
            organization=owner.organization_id if owner else None,
            resource=job_id,
            resulting_state=status,
        ),
    )
