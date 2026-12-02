import csv
import io
from datetime import UTC, date, datetime
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.workspace import workspace_reader
from app.core.config import settings
from app.core.database import get_db
from app.core.security import CurrentUser
from app.models import Stage3Examiner
from app.security.audit.capture import capture, prepared
from app.security.authorization import (
    authorized_esr_ids,
    project_workspace,
    require_permission,
    revalidate_staff_access,
)
from app.security.errors import PublicError, SecurityRejection
from app.security.privacy import PrivateJSONResponse, project_fields
from app.security.privacy_reports import report_size, report_view, require_export
from app.services.qa_pipeline import record_qa_audit_event
from app.services.reporting import (
    daily_status_report,
    ecr_challenge_window,
    examiner_status_report,
    monthly_reconciliation_report,
    monthly_travel_report,
    turnaround_record,
    turnaround_summary,
)
from app.services.workspace_store import get_state, save_next_state

router = APIRouter(
    prefix="/reports", tags=["Operational reports"], default_response_class=PrivateJSONResponse,
)
ReportFormat = Literal["json", "csv"]


def _csv_cell(value):
    if isinstance(value, str) and (value.startswith(("\t", "\r", "\n"))
            or value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


def _out(data: dict, fmt: ReportFormat, filename: str, user: CurrentUser,
         db: Session, state: dict, *, download=False):
    data = report_view(data)
    if fmt == "json":
        response = PrivateJSONResponse(data)
        report_size(response.body, export=download, actor=user.user_id)
        if download:
            response.headers["Content-Disposition"] = f'attachment; filename="{filename}.json"'
        prepared(db, user, "operational_report", state=state, export=download)
        return response
    rows = data.get("rows")
    if rows is None:
        rows = [
            {"recordType": kind, **row}
            for key, kind in (("contentionDispositions", "contention-disposition"), ("openRework", "open-rework"))
            for row in data.get(key, [])
        ]
    if not rows:
        rows = [{key: data[key] for key in ("report", "date", "month", "asOf", "pending", "completed", "cancelled")
                 if key in data}]
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=sorted({key for row in rows for key in row}))
    writer.writeheader()
    writer.writerows({key: _csv_cell(value) for key, value in row.items()} for row in rows)
    body = stream.getvalue().encode("utf-8")
    report_size(body, export=True, actor=user.user_id)
    prepared(db, user, "operational_report", state=state, export=True)
    return Response(body, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'})


def _report_state(db: Session, user: CurrentUser, permission: str, fmt: ReportFormat = "json") -> dict:
    if settings.app_env != "dev":
        raise PublicError(404, "Operational reports are unavailable in this workspace.")
    require_permission(user, permission)
    if fmt == "csv":
        require_export(user)
    state = get_state(db, initialize=False)
    projected = project_workspace(db, user, state)
    revalidate_staff_access(db, user, state, set(projected.get("esrsById", {})))
    return projected


def _parse_month(month: str) -> tuple[int, int]:
    year, number = map(int, month.split("-"))
    if year < 1 or number not in range(1, 13):
        raise PublicError(422, "Choose a valid reporting month.")
    return year, number


class ECRRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reworkEsrId: str = Field(min_length=1, max_length=100)
    ecrReference: str = Field(min_length=1, max_length=120)
    receivedAt: str = Field(min_length=10, max_length=40)
    challengeSubmittedAt: str | None = Field(default=None, min_length=10, max_length=40)
    note: str = Field(default="", max_length=1000)


@router.get("/daily-nightly-status")
def daily(fmt: ReportFormat = Query("json", alias="format"), day: date | None = Query(None, alias="date"),
          db: Session = Depends(get_db), user: CurrentUser = Depends(workspace_reader)):
    day = day or date.today()
    state = _report_state(db, user, "case:read", fmt)
    return _out(daily_status_report(state, day), fmt, f"daily-nightly-status-{day}", user, db, state)


@router.get("/monthly-reconciliation")
def recon(month: str = Query(pattern=r"^\d{4}-\d{2}$"), fmt: ReportFormat = Query("json", alias="format"),
          db: Session = Depends(get_db), user: CurrentUser = Depends(workspace_reader)):
    state = _report_state(db, user, "delivery:reconcile", fmt)
    return _out(monthly_reconciliation_report(state, *_parse_month(month)),
                fmt, f"monthly-reconciliation-{month}", user, db, state)


@router.get("/monthly-status-travel")
def travel(month: str = Query(pattern=r"^\d{4}-\d{2}$"), fmt: ReportFormat = Query("json", alias="format"),
           db: Session = Depends(get_db), user: CurrentUser = Depends(workspace_reader)):
    state = _report_state(db, user, "appointment:read", fmt)
    return _out(monthly_travel_report(state, *_parse_month(month)),
                fmt, f"monthly-status-travel-{month}", user, db, state)


@router.get("/examiner-status")
def examiners(day: date | None = Query(None, alias="date"), fmt: ReportFormat = Query("json", alias="format"),
              db: Session = Depends(get_db), user: CurrentUser = Depends(workspace_reader)):
    day = day or date.today()
    state = _report_state(db, user, "appointment:read", fmt)
    linked = {
        record["examinerId"]
        for key in ("appointmentsById", "examinationsById")
        for record in state.get(key, {}).values()
        if record.get("examinerId")
    }
    records = db.scalars(select(Stage3Examiner).where(Stage3Examiner.examiner_id.in_(linked))).all() if linked else []
    return _out(examiner_status_report(state, day, records), fmt,
                f"examiner-status-{day}", user, db, state)


@router.get("/turnaround")
def turnaround(download: bool = False, db: Session = Depends(get_db), user: CurrentUser = Depends(workspace_reader)):
    if download:
        require_export(user)
    state = _report_state(db, user, "delivery:prepare")
    snapshot = datetime.now(UTC)
    rows = [turnaround_record(state, esr, snapshot) for esr in state.get("esrsById", {}).values()]
    return _out(
        {"report": "esr-turnaround", "formulaStatus": "VA-MDE-contract-v1",
         "asOf": snapshot.isoformat(), "metrics": turnaround_summary(rows), "rows": rows},
        "json", "esr-turnaround", user, db, state, download=download,
    )


@router.post("/ecr-reconsiderations")
def record_ecr(body: ECRRequest, db: Session = Depends(get_db), user: CurrentUser = Depends(workspace_reader)):
    if settings.app_env != "dev":
        raise PublicError(404, "Operational reports are unavailable in this workspace.")
    require_permission(user, "delivery:reconcile")
    state = get_state(db, initialize=False)
    target = body.reworkEsrId
    revalidate_staff_access(db, user, state, {target})
    if state["esrsById"][target].get("esrType") != "rework":
        raise PublicError(404, "Stage 6 rework ESR not found.")
    try:
        deadline, status = ecr_challenge_window(body.receivedAt, body.challengeSubmittedAt)
    except ValueError as exc:
        raise PublicError(422, "Enter valid ECR dates within the seven-day challenge window.") from exc
    key = f"ecr-{uuid4()}"
    row = {
        "id": key, "reworkEsrId": target, "ecrReference": body.ecrReference,
        "receivedAt": body.receivedAt, "challengeDeadline": deadline.isoformat(),
        "challengeSubmittedAt": body.challengeSubmittedAt, "status": status,
        "note": body.note, "recordedBy": user.user_id,
    }
    state.setdefault("ecrReconsiderationsById", {})[key] = row
    save_next_state(db, state["revision"], state)
    record_qa_audit_event(db, user.user_id, "stage6-ecr-reconsideration-recorded", target,
                          {"ecrId": key, "status": status})
    capture(db, user, "delivery.local_committed", "record_ecr", esr=target, resource=key)
    db.commit()
    return {"ok": True, "record": _ecr_view(row)}


def _ecr_view(row: dict) -> dict:
    return project_fields({field: row[field] for field in (
        "id", "reworkEsrId", "ecrReference", "receivedAt", "challengeDeadline",
        "challengeSubmittedAt", "status", "note", "recordedBy",
    ) if field in row})


@router.get("/ecr-reconsiderations")
def list_ecr(case_id: str | None = Query(None, max_length=100), db: Session = Depends(get_db),
             user: CurrentUser = Depends(workspace_reader)):
    if settings.app_env != "dev":
        raise PublicError(404, "Operational reports are unavailable in this workspace.")
    require_permission(user, "delivery:reconcile")
    state = get_state(db, initialize=False)
    visible = authorized_esr_ids(db, user, state)
    if case_id is not None:
        revalidate_staff_access(db, user, state, {case_id})
        visible &= {case_id}
    records = [_ecr_view(row) for row in state.get("ecrReconsiderationsById", {}).values()
               if row.get("reworkEsrId") in visible]
    if len(records) > settings.privacy_report_max_rows:
        raise SecurityRejection(413, "privacy_report_row_limit", "The results exceed the report limit.")
    response = PrivateJSONResponse({"records": records})
    report_size(response.body)
    prepared(db, user, "ecr_report", esr=case_id, state={
        "revision": state["revision"],
        "esrsById": {row["reworkEsrId"]: {} for row in records},
    })
    return response
