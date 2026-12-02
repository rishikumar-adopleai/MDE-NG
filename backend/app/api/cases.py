from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.workspace import workspace_reader
from app.core.database import get_db
from app.core.security import CurrentUser
from app.security.audit.capture import prepared
from app.security.errors import PublicError
from app.security.authorization import project_workspace, require_case_access
from app.security.privacy import PrivateJSONResponse
from app.services.workspace_store import get_state

router = APIRouter(tags=["Cases"], default_response_class=PrivateJSONResponse)


@router.get("/cases")
def list_cases(query: str = "", stage: str | None = None, status: str | None = None,
               db: Session = Depends(get_db), _user: CurrentUser = Depends(workspace_reader)) -> dict[str, object]:
    state = get_state(db, initialize=False)
    scoped = project_workspace(db, _user, state)
    cases = list(scoped.get("esrsById", {}).values())
    if query:
        lowered = query.casefold()
        veterans = scoped.get("veteransById", {})
        cases = [item for item in cases if any(
            lowered in str(value or "").casefold()
            for value in (item.get("id"), item.get("sourceReference"),
                          (veterans.get(item.get("veteranId")) or {}).get("displayName"))
        )]
    if stage:
        case_ids = {item["esrId"] for item in scoped.get("workItemsById", {}).values()
                    if item.get("stage") == stage and item.get("status") not in {"completed", "cancelled"}}
        cases = [item for item in cases if item.get("id") in case_ids]
    if status:
        cases = [item for item in cases if item.get("intakeStatus") == status]
    prepared(db, _user, "case_list", state={
        "revision": state["revision"], "esrsById": {item["id"]: item for item in cases},
    })
    return {"items": cases, "count": len(cases), "filters": {"stage": stage}}


@router.get("/cases/{esr_id}")
def get_case(esr_id: str, db: Session = Depends(get_db), _user: CurrentUser = Depends(workspace_reader)) -> dict[str, object]:
    state = get_state(db, initialize=False)
    require_case_access(db, _user, esr_id, state)
    scoped = project_workspace(db, _user, state, only_esr=esr_id)
    esr = scoped.get("esrsById", {}).get(esr_id)
    if not esr:
        raise PublicError(status_code=404, detail="Case not found.")
    prepared(db, _user, "case_detail", esr=esr_id)
    return {"esr": esr, "veteran": scoped.get("veteransById", {}).get(esr.get("veteranId")),
            "contentions": [scoped.get("contentionsById", {}).get(item_id) for item_id in esr.get("contentionIds", [])],
            "workItems": [item for item in scoped.get("workItemsById", {}).values() if item.get("esrId") == esr_id]}
