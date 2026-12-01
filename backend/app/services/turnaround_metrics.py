"""Dedicated VA MDE contract ADC/ADP and ESR turnaround calculations."""
from datetime import datetime,timezone

def _dt(value):
    if not value: return None
    try:
        parsed=datetime.fromisoformat(str(value).replace("Z","+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (ValueError,TypeError): return None
def _timestamp_source(row, keys, default):
    for key in keys:
        value=_dt(row.get(key))
        if value:return value,("va-das" if "das" in key.lower() else default)
    return None,None

def _group(state,esr):
    vet=(state.get("veteransById") or {}).get(esr.get("veteranId"),{})
    raw=vet.get("serviceGroup",esr.get("serviceGroup"))
    try:number=int(str(raw).strip().lower().removeprefix("group ").strip())
    except (TypeError,ValueError):number=None
    return {"serviceGroup":number,"serviceGroupClass":"international" if number==6 else "domestic" if number in range(1,6) else "unclassified"}

def _terminal_contention_time(state,esr,contention):
    cid=contention.get("id"); disposition=contention.get("simulatedDisposition") or contention.get("disposition")
    if disposition=="cancelled" or contention.get("status")=="cancelled":
        at,source=_timestamp_source(contention,("dasCancellationReceivedAt","cancellationReceivedAt","cancellationAt","cancelledAt"),"local-simulation")
        if at:return at,source
        events=[_dt(event.get("at")) for event in (state.get("activitiesById") or {}).values() if event.get("esrId")==esr.get("id") and event.get("entityId")==cid and event.get("action")=="simulated-contention-cancelled"]
        events=[event for event in events if event]
        return (max(events),"local-simulation") if events else (_dt(contention.get("updatedAt")),"local-simulation")
    packages=[p for p in (state.get("resultsPackagesById") or {}).values() if p.get("esrId")==esr.get("id")]
    for package in packages:
        delivery=(package.get("contentionDeliveries") or {}).get(cid) or {}
        confirmed=delivery.get("receiptConfirmationStatus")=="confirmed" or delivery.get("vaReviewOutcome")=="accepted"
        if not confirmed or delivery.get("rapTransmissionStatus") not in {"sent",None}:continue
        at,source=_timestamp_source(delivery,("dasRapReceivedAt","rapReceivedAtDas","dasReceiptConfirmedAt","receiptConfirmedAt","rapSentAt"),"local-simulation")
        if at:return at,source
    return None,None

def _terminal_time(state,esr):
    explicit=_dt(esr.get("dasTerminalDispositionAt") or esr.get("terminalDispositionAt") or esr.get("workflowClosedAt") or (esr.get("stageTimestamps") or {}).get("closedAt"))
    explicit_source="va-das" if esr.get("dasTerminalDispositionAt") else "local-simulation"
    ids=esr.get("contentionIds") or []
    contentions=state.get("contentionsById") or {}
    if ids:
        linked=[contentions[cid] for cid in ids if cid in contentions]
        if len(linked)!=len(ids):
            return None,None
        events=[_terminal_contention_time(state,esr,contention) for contention in linked]
        if all(at for at,_source in events):
            return max(at for at,_source in events if at),("va-das" if all(source=="va-das" for _at,source in events) else "local-simulation")
        return None,None
    return explicit,(explicit_source if explicit else None)

def _hold_days(state,esr_id,start,end):
    events=sorted((x for x in (state.get("activitiesById") or {}).values() if x.get("esrId")==esr_id),key=lambda x:str(x.get("at") or ""));opened={};intervals=[]
    for event in events:
        at=_dt(event.get("at"));entity=str(event.get("entityId") or "");action=event.get("action")
        if not at or not entity:continue
        if action in {"triage-contention-clarified","va-clarification-requested","clarification-requested"}:opened[entity]=at
        elif action in {"triage-clarification-answered","va-clarification-answered","clarification-answered"}:
            began=opened.pop(entity,None)
            if began:
                left,right=max(start,began),min(end,at)
                if right>left:intervals.append((left,right))
    for began in opened.values():
        left=max(start,began)
        if end>left:intervals.append((left,end))
    merged=[]
    for left,right in sorted(intervals):
        if merged and left<=merged[-1][1]:merged[-1][1]=max(merged[-1][1],right)
        else:merged.append([left,right])
    return sum((right-left).total_seconds()/86400 for left,right in merged)

def _special_exclusion(state,esr):
    vet=(state.get("veteransById") or {}).get(esr.get("veteranId"),{})
    flags=[]
    groups={"force-majeure":("forceMajeure","isForceMajeure","forceMajeureExclusion"),"housebound":("housebound","isHousebound"),"incarcerated":("incarcerated","isIncarcerated")}
    for label,keys in groups.items():
        if any(source.get(key) is True for source in (esr,vet) for key in keys):flags.append(label)
    circumstances=esr.get("slaExclusions") or esr.get("specialCircumstances") or vet.get("slaExclusions") or []
    text=(" ".join(map(str,circumstances)) if isinstance(circumstances,(list,tuple,set)) else str(circumstances)).lower().replace("_"," ").replace("-"," ")
    for label in groups:
        if label.replace("-"," ") in text and label not in flags:flags.append(label)
    return flags

def turnaround_record(state,esr,now=None):
    start,start_source=_timestamp_source(esr,("aepReceivedAtDas","dasAepReceivedAt","vaDasAepReceivedAt","aepRecordedAt","receivedAt"),"local-simulation")
    terminal,terminal_source=_terminal_time(state,esr); snapshot=now or datetime.now(timezone.utc)
    raw_status=esr.get("esrCompletionStatus") or esr.get("workflowDisposition") or ("completed" if terminal else "pending")
    completed=raw_status=="completed" or bool(terminal and esr.get("workflowClosedAt"))
    status="completed" if completed else raw_status
    end=(terminal if completed else snapshot)
    hold=_hold_days(state,esr.get("id",""),start,end) if start and end else 0.0
    elapsed=max(0,(end-start).total_seconds()/86400) if start and end else None
    net=max(0,elapsed-hold) if elapsed is not None else None
    group=_group(state,esr);exclusions=_special_exclusion(state,esr) if group["serviceGroupClass"]=="domestic" else []
    return {"esrId":esr.get("id"),"status":status,"startAt":start.isoformat() if start else None,"clockStartSource":start_source,"terminalAt":terminal.isoformat() if terminal else None,"clockStopSource":terminal_source,"asOf":snapshot.isoformat() if not completed else None,"elapsedCalendarDays":round(elapsed,4) if elapsed is not None else None,"clarificationHoldDays":round(hold,4),"netElapsedCalendarDays":round(net,4) if net is not None else None,"slaExcluded":bool(exclusions),"slaExclusionReasons":exclusions,**group}

def _metric(rows,metric):
    missing=sum(row.get(metric) is None for row in rows)
    value=round(sum(row[metric] for row in rows if row.get(metric) is not None)/len(rows),2) if rows and missing==0 else None
    return value,missing

def turnaround_summary(rows):
    result={}
    for label,target_dom,target_int in (("domestic",30,26),("international",40,40)):
        group=[r for r in rows if r["serviceGroupClass"]==label]
        completed=[r for r in group if r["status"]=="completed" and not r["slaExcluded"]]
        pending=[r for r in group if r["status"] not in {"completed","cancelled"} and not r["slaExcluded"]]
        adc,adc_missing=_metric(completed,"netElapsedCalendarDays");adp,adp_missing=_metric(pending,"netElapsedCalendarDays")
        target_adc=target_dom if label=="domestic" else target_int;target_adp=target_int if label=="international" else 26
        result[label]={"adc":adc,"completedCount":len(completed),"adcMissingClockCount":adc_missing,"adcTargetDays":target_adc,"adcTargetMet":adc<=target_adc if adc is not None else None,"adp":adp,"pendingCount":len(pending),"adpMissingClockCount":adp_missing,"adpTargetDays":target_adp,"adpTargetMet":adp<=target_adp if adp is not None else None,"excludedFromDomesticSlaCount":sum(r["slaExcluded"] for r in group)}
    unknown=[r for r in rows if r["serviceGroupClass"]=="unclassified"];closed=[r for r in unknown if r["status"]=="completed"];open_rows=[r for r in unknown if r["status"] not in {"completed","cancelled"}]
    adc,_=_metric(closed,"netElapsedCalendarDays");adp,_=_metric(open_rows,"netElapsedCalendarDays")
    result["unclassified"]={"adc":adc,"completedCount":len(closed),"adp":adp,"pendingCount":len(open_rows)}
    return result
