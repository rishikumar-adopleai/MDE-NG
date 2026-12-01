"""Operational report projection and export controls."""

from app.core.config import settings
from app.security.authentication_events import auth_event
from app.security.errors import SecurityRejection
from app.security.privacy import project_fields

_REPORT_FIELDS = {
    "daily-nightly-status": ("rows", "esrId status serviceGroup serviceGroupClass"),
    "monthly-status-travel": (
        "rows",
        "appointmentId esrId examinerId startsAt modality travelDistanceMiles "
        "specialTransportRequired corReceipt",
    ),
    "examiner-status": (
        "rows",
        "examinerId status validLicense validTraining activityWithin12Months",
    ),
    "esr-turnaround": (
        "rows",
        "esrId status startAt clockStartSource terminalAt clockStopSource asOf "
        "elapsedCalendarDays clarificationHoldDays netElapsedCalendarDays slaExcluded "
        "serviceGroup serviceGroupClass",
    ),
}
_RECON_FIELDS = {
    "contentionDispositions": "contentionId esrId disposition at",
    "openRework": "esrId originalEsrId route",
}
_REPORT_METADATA = frozenset(
    {
        "report",
        "date",
        "month",
        "asOf",
        "pending",
        "completed",
        "cancelled",
        "formulaStatus",
        "metrics",
    }
)
_SCALAR_TYPES = (str, int, float, bool, type(None))


def report_view(data: dict) -> dict:
    name = data["report"]
    fields = _RECON_FIELDS if name == "monthly-reconciliation" else dict([_REPORT_FIELDS[name]])
    result = {key: data[key] for key in _REPORT_METADATA if key in data}
    total = 0
    for key, columns in fields.items():
        allowed = columns.split()
        rows = data.get(key, ())
        total += len(rows)
        if total > settings.privacy_report_max_rows:
            raise SecurityRejection(
                413, "privacy_report_row_limit", "Narrow the report date range."
            )
        result[key] = [
            {
                field: row[field]
                for field in allowed
                if field in row and isinstance(row[field], _SCALAR_TYPES)
            }
            for row in rows
        ]
    return project_fields(result)


def require_export(user) -> None:
    if user.role != "staff" or "privacy:export" not in user.permissions:
        raise SecurityRejection(
            403, "privacy_export_denied", "Report export requires export access."
        )


def report_size(body: bytes, *, export: bool = False, actor: str | None = None) -> None:
    if len(body) > settings.privacy_report_max_bytes:
        raise SecurityRejection(
            413, "privacy_report_byte_limit", "The report exceeds the size limit."
        )
    if export:
        auth_event("privacy_export", "approved_operational_fields", actor)
