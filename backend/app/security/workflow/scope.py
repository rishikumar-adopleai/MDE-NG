"""Reduce execution input while preserving the full authoritative snapshot in Python."""

from app.security.errors import SecurityRejection
from app.services.workspace_store import WORKSPACE_MAPS

# These actions operate on one ordinary ESR and do not perform global matching
# or traverse an original ESR during linked rework.
_SCOPED = {
    "saveDBQDraft",
    "validateDBQ",
    "reviewDiagnostic",
    "recordDiagnosticResult",
    "recordDiagnosticException",
    "recordExamEncounter",
    "completeClinicalReview",
    "requestCorrection",
    "resubmitCorrection",
    "addQAFinding",
    "resolveQAFinding",
}


def clinical_runner_state(state: dict, action: str, targets: set[str]) -> dict:
    if action not in _SCOPED or len(targets) != 1:
        return state
    esr = next(iter(targets))
    case = state.get("esrsById", {}).get(esr) or {}
    if not case or case.get("linkedOriginalEsrId") or case.get("reworkDetails"):
        return state
    compact = {key: state[key] for key in ("revision", "updatedAt") if key in state}
    for name in WORKSPACE_MAPS:
        compact[name] = {
            key: row for key, row in state.get(name, {}).items() if row.get("esrId") == esr
        }
    compact["esrsById"] = {esr: case}
    compact["dbqVersionsById"] = {
        key: row
        for key, row in state.get("dbqVersionsById", {}).items()
        if row.get("dbqId") in compact["dbqsById"]
    }
    for collection, ids in (
        ("veteransById", [case.get("veteranId")]),
        (
            "examinersById",
            [
                row.get("examinerId")
                for rows in (compact["examinationsById"], compact["appointmentsById"])
                for row in rows.values()
            ],
        ),
        ("facilitiesById", [row.get("facilityId") for row in compact["appointmentsById"].values()]),
    ):
        compact[collection] = {
            ref: state[collection][ref] for ref in set(ids) if ref in state.get(collection, {})
        }
    return compact


def merge_scoped_result(state: dict, compact: dict, updated: dict) -> dict:
    if compact is state:
        return updated
    result = {**state, "revision": updated["revision"], "updatedAt": updated["updatedAt"]}
    for collection, old in compact.items():
        if not isinstance(old, dict) or old == updated.get(collection):
            continue
        actual = state.get(collection, {})
        if (updated[collection].keys() - old.keys()) & actual.keys():
            raise SecurityRejection(
                409, "workflow_scope_violation", "The workflow returned an invalid change."
            )
        result[collection] = {
            **{key: row for key, row in actual.items() if key not in old},
            **updated[collection],
        }
    return result
