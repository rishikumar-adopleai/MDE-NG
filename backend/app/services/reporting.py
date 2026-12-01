"""Contractual Stage 6 turnaround and operational report calculations."""
from __future__ import annotations
import calendar
from datetime import date, datetime, timedelta, timezone

def _dt(value):
    if not value: return None
    try:
        parsed=datetime.fromisoformat(str(value).replace("Z","+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (ValueError,TypeError): return None

from app.services.turnaround_metrics import _group,turnaround_record,turnaround_summary
def ecr_challenge_window(received_at,submitted_at=None,today=None):
    received=date.fromisoformat(str(received_at)[:10]);submitted=date.fromisoformat(str(submitted_at)[:10]) if submitted_at else None;deadline=received+timedelta(days=7);current=today or date.today()
    if submitted and submitted<received:raise ValueError("Challenge date cannot be earlier than ECR receipt.")
    if submitted and submitted>deadline:raise ValueError("The challenge was submitted outside the seven-calendar-day window.")
    return deadline,("submitted-on-time" if submitted else ("window-open" if current<=deadline else "window-expired"))

def daily_status_report(state,day):
    rows=[]
    for esr in (state.get("esrsById") or {}).values():
        received=_dt(esr.get("aepRecordedAt") or esr.get("receivedAt"));closed=_dt(esr.get("workflowClosedAt") or (esr.get("stageTimestamps") or {}).get("closedAt"))
        if (received and received.date()==day) or (closed and closed.date()==day):rows.append({"esrId":esr.get("id"),"status":esr.get("esrCompletionStatus") or esr.get("workflowDisposition") or ("completed" if closed else "pending"),**_group(state,esr)})
    return {"report":"daily-nightly-status","date":day.isoformat(),**{key:sum(r["status"]==key for r in rows) for key in ("pending","completed","cancelled")},"rows":rows}

def monthly_reconciliation_report(state,year,month):
    lo,hi=date(year,month,1),date(year,month,calendar.monthrange(year,month)[1]);dispositions=[]
    for c in (state.get("contentionsById") or {}).values():
        at=_dt(c.get("dispositionAt") or c.get("updatedAt"));disp=c.get("simulatedDisposition") or c.get("disposition")
        if at and lo<=at.date()<=hi and disp in {"accepted","cancelled","rap-delivered"}:dispositions.append({"contentionId":c.get("id"),"esrId":c.get("esrId"),"disposition":disp,"at":at.isoformat()})
    rework=[{"esrId":e.get("id"),"originalEsrId":e.get("linkedOriginalEsrId"),"route":(e.get("reworkDetails") or {}).get("reworkRoute")} for e in (state.get("esrsById") or {}).values() if e.get("esrType")=="rework" and not e.get("workflowClosedAt")]
    return {"report":"monthly-reconciliation","month":f"{year:04d}-{month:02d}","contentionDispositions":dispositions,"openRework":rework}

def monthly_travel_report(state,year,month):
    lo,hi=date(year,month,1),date(year,month,calendar.monthrange(year,month)[1]);rows=[]
    for a in (state.get("appointmentsById") or {}).values():
        starts=_dt(a.get("startsAt"))
        if not starts or not lo<=starts.date()<=hi:continue
        logistics=a.get("localLogistics") or {};esr=(state.get("esrsById") or {}).get(a.get("esrId"),{});examiner=(state.get("examinersById") or {}).get(a.get("examinerId"),{})
        rows.append({"appointmentId":a.get("id"),"esrId":a.get("esrId"),"examinerId":a.get("examinerId"),"examinerName":a.get("examinerName") or examiner.get("displayName"),"claimantId":esr.get("veteranId"),"startsAt":starts.isoformat(),"modality":a.get("modality"),"travelDistanceMiles":logistics.get("travelDistanceMiles"),"specialTransportRequired":logistics.get("specialTransportRequired"),"corReceipt":a.get("corReceipt") or esr.get("corReceipt") or "not-recorded"})
    return {"report":"monthly-status-travel","month":f"{year:04d}-{month:02d}","rows":rows}

def examiner_status_report(state,as_of,examiner_records=None):
    """Classify examiners using normalized Stage 3 credentials and workspace activity.

    ``examiner_records`` is the Stage3Examiner table when available. The workspace
    map remains a compatibility fallback for callers without a database query.
    """
    cutoff=datetime.combine(as_of-timedelta(days=365),datetime.min.time(),tzinfo=timezone.utc);rows=[]
    source=examiner_records if examiner_records is not None else list((state.get("examinersById") or {}).values())
    for raw in source:
        if isinstance(raw,dict):
            e=dict(raw)
            data=e.get("data_json") or e.get("dataJson") or {}
            examiner_id=e.get("examiner_id") or e.get("id") or e.get("examinerId")
            name=e.get("doctor_name") or e.get("displayName") or e.get("doctorName")
            status=e.get("status")
            license_status=e.get("license_status") or e.get("licenseStatus")
            license_expiry=e.get("license_expiry_date") or e.get("licenseExpiryDate")
        else:
            data=raw.data_json or {}
            examiner_id=raw.examiner_id
            name=raw.doctor_name
            status=raw.status
            license_status=raw.license_status
            license_expiry=raw.license_expiry_date
        licenses=data.get("licenses") or e.get("licenses",[]) if isinstance(raw,dict) else data.get("licenses") or []
        if not licenses and (license_status or license_expiry):
            licenses=[{"licenseStatus":license_status,"licenseExpiryDate":license_expiry}]
        valid_license=any(
            str(x.get("licenseStatus") or x.get("status") or "").lower()=="active"
            and _dt(x.get("licenseExpiryDate")) is not None
            and _dt(x.get("licenseExpiryDate")).date()>=as_of
            for x in licenses
        )
        certifications=data.get("certifications") or (e.get("certifications",[]) if isinstance(raw,dict) else [])
        training=data.get("training") or (e.get("training",[]) if isinstance(raw,dict) else [])
        training_items=[*certifications,*training]
        valid_training=any(
            str(x.get("status") or "").lower() in {"current","active","valid","completed"}
            and (not (x.get("expiresAt") or x.get("expiryDate")) or
                 ((_dt(x.get("expiresAt") or x.get("expiryDate"))) is not None and
                  _dt(x.get("expiresAt") or x.get("expiryDate")).date()>=as_of))
            and any(word in str(x.get("certificationName") or x.get("course") or x.get("name") or "").casefold()
                    for word in ("c&p","lms","training","retraining"))
            for x in training_items
        )
        recent=any((x.get("examinerId")==examiner_id or x.get("entityId")==examiner_id) and (_dt(x.get("at")) or datetime.min.replace(tzinfo=timezone.utc))>=cutoff for x in (state.get("activitiesById") or {}).values()) or any(a.get("examinerId")==examiner_id and a.get("status") in {"completed","attended"} and (_dt(a.get("startsAt")) or datetime.min.replace(tzinfo=timezone.utc))>=cutoff for a in (state.get("appointmentsById") or {}).values())
        active=str(status or "").lower()=="active" and valid_license and valid_training and recent
        rows.append({"examinerId":examiner_id,"name":name,"status":"Active" if active else "Inactive","validLicense":valid_license,"validTraining":valid_training,"activityWithin12Months":recent})
    return {"report":"examiner-status","asOf":as_of.isoformat(),"rows":rows}
