"""Validate the write set returned by the development workflow subprocess."""

from app.security.errors import SecurityRejection

_NODE_MAPS = {
    "recordExamEncounter": "appointments examinations",
    "recordDiagnosticException": "diagnosticOrders",
    "recordDiagnosticResult": "diagnosticOrders diagnosticResults",
    "reviewDiagnostic": "diagnosticOrders diagnosticResults",
    "saveDBQDraft": "dbqs dbqVersions",
    "validateDBQ": "dbqs",
    "completeClinicalReview": "dbqs examinations qaReviews qaFindings",
    "requestCorrection": (
        "qaFindings qaReviews dbqs examinations correctionRequests resultsPackages"
    ),
    "addQAFinding": "qaReviews qaFindings resultsPackages",
    "resubmitCorrection": "dbqs dbqVersions qaReviews examinations correctionRequests",
    "resolveQAFinding": "qaFindings",
    "runQAChecklist": "qaReviews qaFindings",
    "approveQAReview": (
        "qaReviews dbqs examinations examinationRequirements correctionRequests"
        " resultsPackages deliveryEvents"
    ),
    **dict.fromkeys(
        (
            "ensureResultsPackage",
            "validateResultsPackage",
            "prepareResultsPackage",
            "simulatePackageTransmission",
            "uploadContentionDocuments",
        ),
        "resultsPackages deliveryEvents",
    ),
    **dict.fromkeys(
        ("createReconciliationTask", "completeReconciliationTask", "recordDeliveryReview"),
        "deliveryEvents",
    ),
    "recordSimulatedPackageResponse": (
        "resultsPackages contentions examinationRequirements qaReviews qaFindings"
        " dbqs examinations correctionRequests deliveryEvents"
    ),
    "recordSimulatedContentionCancellation": (
        "contentions examinations appointments correctionRequests resultsPackages deliveryEvents"
    ),
    "closeESR": "esrs resultsPackages deliveryEvents reworkAnalytics",
    "decideInsight": "aiInsights",
    "sendContentionRap": "resultsPackages contentions esrs deliveryEvents",
    "createLinkedReworkESR": "esrs contentions deliveryEvents reworkAnalytics",
    "assessReworkESR": (
        "esrs contentions examinationRequirements examinations appointments dbqs"
        " dbqVersions qaReviews qaFindings resultsPackages reworkAnalytics"
    ),
    "updateReworkRootCause": "reworkAnalytics",
}
NODE_MAPS = {
    action: {f"{name}ById" for name in maps.split()} | {"activitiesById", "workItemsById"}
    for action, maps in _NODE_MAPS.items()
}
_IMMUTABLE = {
    "id",
    "esrId",
    "veteranId",
    "dbqId",
    "examinationId",
    "orderId",
    "qaReviewId",
    "createdAt",
    "organizationId",
    "linkedOriginalEsrId",
    "formType",
    "formVersion",
    "examinerId",
    "facilityId",
    "slotId",
    "clinicalAttestation",
    "parentVersionId",
    "authoredBy",
    "originalEsrId",
    "reworkSourceVersionId",
}
_AUTH_FIELDS = {
    "permissions",
    "role",
    "roles",
    "operatorPermissions",
    "accountId",
    "organizationId",
    "clinicalAttestation",
    "parentVersionId",
    "provenance",
}
_DBQ_FIELDS = {
    "saveDBQDraft": {
        "values",
        "status",
        "validationErrors",
        "versionIds",
        "currentVersionId",
        "localReviewState",
    },
    "validateDBQ": {"validationErrors"},
    "completeClinicalReview": {
        "status",
        "validationErrors",
        "localReviewState",
        "reviewerId",
        "reviewedAt",
        "signedVersionId",
        "localAttestation",
    },
    "resubmitCorrection": {
        "values",
        "status",
        "validationErrors",
        "versionIds",
        "currentVersionId",
        "localReviewState",
        "reviewerId",
        "reviewedAt",
    },
}
_NEW_RECORDS = {
    "recordDiagnosticResult": {"diagnosticResultsById"},
    "saveDBQDraft": {"dbqVersionsById"},
    "completeClinicalReview": {"qaReviewsById"},
    "requestCorrection": {"correctionRequestsById"},
    "addQAFinding": {"qaFindingsById"},
    "resubmitCorrection": {"dbqVersionsById"},
    "runQAChecklist": {"qaFindingsById"},
    "approveQAReview": {"resultsPackagesById", "deliveryEventsById"},
    "ensureResultsPackage": {"resultsPackagesById", "deliveryEventsById"},
    "recordSimulatedPackageResponse": {
        "qaFindingsById",
        "examinationRequirementsById",
        "deliveryEventsById",
    },
    "assessReworkESR": {
        "examinationRequirementsById",
        "examinationsById",
        "appointmentsById",
        "dbqsById",
        "dbqVersionsById",
        "qaReviewsById",
        "qaFindingsById",
        "resultsPackagesById",
    },
    "createLinkedReworkESR": {
        "esrsById",
        "contentionsById",
        "deliveryEventsById",
        "reworkAnalyticsById",
    },
}


_RESULT_FIELDS = {
    "validateDBQ": {"errors"},
    "completeClinicalReview": {"entityId"},
    "requestCorrection": {"entityId"},
    "addQAFinding": {"findingId"},
    "runQAChecklist": {"checks", "failedCount"},
    "approveQAReview": {"entityId", "packageReady"},
    "recordSimulatedPackageResponse": {"entityId"},
    "createLinkedReworkESR": {"reworkEsrId", "analyticsId"},
}
_RESULT_REFERENCES = {
    "completeClinicalReview": {"entityId": "qaReviewsById"},
    "requestCorrection": {"entityId": "dbqsById"},
    "addQAFinding": {"findingId": "qaFindingsById"},
    "approveQAReview": {"entityId": "resultsPackagesById"},
    "createLinkedReworkESR": {"reworkEsrId": "esrsById", "analyticsId": "reworkAnalyticsById"},
}
_FIELD_LIMITS = {
    "reviewDiagnostic": {
        "diagnosticOrdersById": {"status"},
        "diagnosticResultsById": {"reviewedAt", "reviewedBy"},
    },
    "recordDiagnosticResult": {"diagnosticOrdersById": {"status", "exception", "resultIds"}},
    "recordDiagnosticException": {"diagnosticOrdersById": {"status", "exception"}},
    "recordExamEncounter": {
        "appointmentsById": {"status", "history"},
        "examinationsById": {"status"},
    },
    "resolveQAFinding": {"qaFindingsById": {"status", "comments", "resolutionHistory"}},
    "updateReworkRootCause": {
        "reworkAnalyticsById": {
            "deficiencyCategory",
            "responsibleStage",
            "correctiveAction",
            "resolutionOutcome",
        },
    },
    "decideInsight": {"aiInsightsById": {"status", "decision", "decidedAt", "decidedBy"}},
}


def _deny() -> None:
    raise SecurityRejection(
        409, "workflow_scope_violation", "The workflow returned an invalid change."
    )


def _owner(state: dict, collection: str, key: str, record: dict) -> str | None:
    if collection == "esrsById":
        return key
    if collection == "dbqVersionsById":
        return (state.get("dbqsById", {}).get(record.get("dbqId")) or {}).get("esrId")
    return record.get("esrId")


def _locked_versions(state: dict) -> set:
    return (
        {item.get("signedVersionId") for item in state.get("dbqsById", {}).values()}
        | {
            key
            for key, item in state.get("dbqVersionsById", {}).items()
            if item.get("clinicalAttestation")
        }
        | {
            review.get("versionId")
            for review in state.get("qaReviewsById", {}).values()
            if review.get("status") == "approved"
        }
    )


def validate_node_changes(
    before: dict, after: dict, action: str, targets: set[str], *, args: list, value: dict
) -> None:
    if (
        not isinstance(after, dict)
        or not isinstance(value, dict)
        or after.get("revision") != before["revision"] + 1
        or not isinstance(after.get("updatedAt"), str)
        or not NODE_MAPS.get(action)
    ):
        _deny()
    if value.keys() - _RESULT_FIELDS.get(action, set()):
        _deny()
    allowed = NODE_MAPS[action]
    created = _NEW_RECORDS.get(action, set()) | {"activitiesById", "workItemsById"}
    if "deliveryEventsById" in allowed:
        created = created | {"deliveryEventsById"}
    case_ids = set(targets)
    if action == "createLinkedReworkESR":
        original = args[0]["originalEsrId"]
        additions = after.get("esrsById", {}).keys() - before.get("esrsById", {}).keys()
        child_id = value.get("reworkEsrId")
        child = after.get("esrsById", {}).get(child_id) or {}
        if (
            additions != {child_id}
            or original not in targets
            or child.get("esrType") != "rework"
            or child.get("linkedOriginalEsrId") != original
            or (child.get("reworkDetails") or {}).get("originalEsrId") != original
            or child.get("veteranId") != before["esrsById"][original].get("veteranId")
        ):
            _deny()
        case_ids.add(child_id)

    references = _RESULT_REFERENCES.get(action, {})
    if action == "recordSimulatedPackageResponse" and args[1] != "accepted":
        references = {
            "entityId": "qaReviewsById"
            if args[1] == "report-fix"
            else "examinationRequirementsById"
        }
    for field, collection in references.items():
        if field in value:
            key = value[field]
            row = after.get(collection, {}).get(key) if isinstance(key, str) else None
            if not row or _owner(after, collection, key, row) not in case_ids:
                _deny()

    locked = _locked_versions(before)
    for collection in (before.keys() | after.keys()) - {"revision", "updatedAt"}:
        old, new = before.get(collection), after.get(collection)
        if old == new:
            continue
        if (
            collection not in allowed
            or not isinstance(new, dict)
            or (old is not None and not isinstance(old, dict))
        ):
            _deny()
        old = old or {}
        for key in old.keys() | new.keys():
            prior, current = old.get(key), new.get(key)
            if prior == current:
                continue
            if current is None:
                if (
                    collection != "workItemsById"
                    or _owner(before, collection, key, prior) not in targets
                ):
                    _deny()
                continue
            if not isinstance(current, dict) or current.get("id") != key:
                _deny()
            owner = _owner(after, collection, key, current)
            if owner not in case_ids or owner not in after.get("esrsById", {}):
                _deny()
            if prior is None:
                if collection not in created or current.keys() & _AUTH_FIELDS:
                    _deny()
                if collection == "dbqsById" and (
                    current.get("signedVersionId") or current.get("localAttestation")
                ):
                    _deny()
                continue
            if collection == "dbqVersionsById" and key in locked:
                _deny()
            changed = {
                field
                for field in prior.keys() | current.keys()
                if prior.get(field) != current.get(field)
            }
            if changed & (_IMMUTABLE | _AUTH_FIELDS | {"approvalHistory"}):
                _deny()
            fields = _FIELD_LIMITS.get(action, {}).get(collection)
            if fields is not None and changed - fields - {"version", "updatedAt"}:
                _deny()
            if collection in {"activitiesById", "deliveryEventsById"}:
                _deny()
            if collection == "dbqsById":
                permitted = _DBQ_FIELDS.get(action, {"status"})
                if not changed <= permitted | {"updatedAt", "version"}:
                    _deny()
                if action in _DBQ_FIELDS and key != args[0]:
                    _deny()
            if collection == "dbqVersionsById" and (
                current.get("dbqId") != args[0]
                or (before.get("dbqsById", {}).get(args[0]) or {}).get("currentVersionId") != key
                or not changed <= {"values", "changeSummary", "updatedAt", "version"}
            ):
                _deny()
