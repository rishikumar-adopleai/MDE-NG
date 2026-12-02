from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import CurrentUser, get_current_user
from app.models import CaseOrganization
from app.security.audit.capture import capture
from app.security.audit.schema import REGISTRY, Event, reference, utc_now
from app.security.audit.storage import canonical
from app.security.authorization import require_case_access, revalidate_staff_access
from app.security.errors import PublicError
from app.security.privacy import PrivateJSONResponse
from app.services.accounts import _connect
from app.services.workspace_store import get_state

router = APIRouter(prefix="/audit", tags=["Audit"], default_response_class=PrivateJSONResponse)
INVESTIGATION = Literal["security-incident", "authorized-review"]
SECURITY_EVENTS = (
    "authentication.denied",
    "authorization.denied",
    "database.failure",
    "system.request_rejected",
    "workflow.denied",
    "document.denied",
    "privacy.denied",
    "authorization.workspace",
    "audit.search",
    "audit.export",
    "audit.alert",
)
CASE_EVENTS = (
    "privacy.response_prepared",
    "privacy.export_prepared",
    "document.changed",
    "clinical.committed",
    "scheduling.committed",
    "qa.committed",
    "delivery.local_committed",
    "workflow.committed",
)


class AuditFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: INVESTIGATION
    scope: Literal["security", "account", "case"] = "security"
    case_id: str | None = Field(default=None, min_length=1, max_length=100)
    event_type: str | None = Field(default=None, max_length=80)
    start: datetime | None = None
    end: datetime | None = None
    before: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    limit: int = Field(default=50, ge=1, le=100)


def _allowed_scope(db: Session, user: CurrentUser, filters: AuditFilters, *, export: bool):
    if user.role != "staff" or user.workspace_modes:
        raise PublicError(403, "Audit access is unavailable for this identity.")
    if export and "audit:export" not in user.permissions:
        raise PublicError(403, "Audit export is not assigned.")
    state = get_state(db, initialize=False)
    if filters.scope == "case":
        if filters.case_id is None:
            raise PublicError(422, "Select one case for clinical audit access.")
        if not {"audit:read:clinical", "clinical:read", "case:read"} <= user.permissions:
            raise PublicError(403, "Clinical audit access is not assigned.")
        require_case_access(db, user, filters.case_id, state)
        revalidate_staff_access(db, user, state, {filters.case_id})
        return CASE_EVENTS
    if filters.case_id:
        raise PublicError(422, "The selected scope does not accept a case.")
    if "audit:read:security" not in user.permissions:
        raise PublicError(403, "Security audit access is not assigned.")
    revalidate_staff_access(db, user, state, set())
    if filters.scope == "account":
        return ("authentication.session", "administration.account")
    return SECURITY_EVENTS


def _query(db: Session, user: CurrentUser, filters: AuditFilters, *, export: bool):
    allowed = _allowed_scope(db, user, filters, export=export)
    end = filters.end or datetime.now(UTC)
    start = filters.start or (end - timedelta(days=7))
    if start.utcoffset() is None or end.utcoffset() is None:
        raise PublicError(422, "Supply timezone-aware audit dates.")
    if not timedelta(0) < end - start <= timedelta(days=31):
        raise PublicError(422, "Choose an audit range of up to 31 days.")
    if filters.event_type:
        if filters.event_type not in REGISTRY:
            raise PublicError(422, "Choose a registered event type.")
        allowed = tuple(event for event in allowed if event == filters.event_type)
    if not allowed:
        return [], None
    values = {f"event{i}": value for i, value in enumerate(allowed)}
    tokens = ",".join(f":{key}" for key in values)
    predicate = f"event_type IN ({tokens})"
    if filters.case_id:
        owner = db.get(CaseOrganization, filters.case_id, populate_existing=True)
        if owner is None:
            raise PublicError(404, "Case not found.")
        predicate += " AND esr_ref=:esr_ref AND organization_ref=:organization_ref"
        values["esr_ref"] = reference("esr", filters.case_id)
        values["organization_ref"] = reference("org", owner.organization_id)
    else:
        predicate += " AND esr_ref IS NULL"
    values.update(
        start=start.astimezone(UTC).isoformat(timespec="microseconds"),
        end=end.astimezone(UTC).isoformat(timespec="microseconds"),
        limit=filters.limit + 1,
    )
    predicate += " AND recorded>=:start AND recorded<=:end"
    if filters.before:
        values["before"] = filters.before
        predicate += (
            " AND sequence < (SELECT sequence FROM audit_chain_entries "
            f"WHERE event_id=:before AND {predicate})"
        )
    sql = (
        f"SELECT payload FROM audit_chain_entries WHERE {predicate} "
        "ORDER BY sequence DESC LIMIT :limit"
    )
    if filters.scope == "account":
        with _connect() as connection:
            rows = connection.execute(sql, values).fetchall()
    else:
        rows = db.execute(text(sql), values).fetchall()
    events = [Event.model_validate_json(row[0]).model_dump() for row in rows[: filters.limit]]
    _allowed_scope(db, user, filters, export=export)
    if filters.case_id:
        current = db.get(CaseOrganization, filters.case_id, populate_existing=True)
        current_ref = reference("org", current.organization_id) if current else None
        if current_ref != values["organization_ref"]:
            raise PublicError(404, "Case not found.")
    return events, events[-1]["event_id"] if len(rows) > filters.limit else None


@router.get("/events")
def search_events(
    filters: Annotated[AuditFilters, Query()],
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    events, cursor = _query(db, user, filters, export=False)
    recorded = capture(
        db, user, "audit.search", filters.purpose, esr=filters.case_id, count=len(events)
    )
    if recorded is None:
        raise PublicError(503, "Audit recording is unavailable.")
    db.commit()
    return PrivateJSONResponse(
        {"events": events, "nextCursor": cursor}, headers={"Cache-Control": "private, no-store"}
    )


@router.get("/export")
def export_events(
    filters: Annotated[AuditFilters, Query()],
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    events, cursor = _query(db, user, filters, export=True)
    identifier = uuid4().hex
    digest = sha256(canonical(events).encode("ascii")).hexdigest()
    body = {
        "manifest": {
            "version": 1,
            "exportId": identifier,
            "generated": utc_now(),
            "scope": filters.scope,
            "recordCount": len(events),
            "sha256": digest,
        },
        "events": events,
        "nextCursor": cursor,
    }
    response = PrivateJSONResponse(
        body,
        headers={
            "Content-Disposition": f'attachment; filename="audit-{identifier}.json"',
            "Cache-Control": "private, no-store",
        },
    )
    if len(response.body) > 262_144:
        raise PublicError(413, "Audit export exceeds the allowed size.")
    recorded = capture(
        db,
        user,
        "audit.export",
        filters.purpose,
        esr=filters.case_id,
        resource=identifier,
        count=len(events),
    )
    if recorded is None:
        raise PublicError(503, "Audit recording is unavailable.")
    db.commit()
    return response
