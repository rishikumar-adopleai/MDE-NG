"""Validate workflow intent before interpreting case identifiers or running a command."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.security.errors import PublicError, SecurityRejection
from app.services.triage import Plan

Id = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[^\s]+$")]
Ids = Annotated[list[Id], Field(min_length=1, max_length=80)]
Note = Annotated[str, Field(max_length=12000)]
Label = Annotated[str, Field(min_length=1, max_length=250)]
Modality = Literal["in-person", "tele-c-and-p", "ace-records-review"]
Channel = Literal["phone", "sms", "email", "mail", "secure-message"]
OutreachOutcome = Literal["pending", "delivered", "answered", "no-response", "returned"]
Values = Annotated[
    dict[Id, Note | int | Annotated[float, Field(allow_inf_nan=False)] | bool | None],
    Field(max_length=600),
]
Deficiency = Literal[
    "missing-measurement",
    "incomplete-rationale",
    "contradictory-findings",
    "missing-diagnostic",
    "technical-upload",
    "unclear-instructions",
    "other",
]
Stage = Literal[
    "Intake",
    "Medical Triage",
    "Scheduling",
    "Clinical Evaluation",
    "Internal QA",
    "VA Delivery & Review",
    "External VA",
    "Pending Assessment",
]


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class TriagePlan(Plan):
    model_config = Intent.model_config


class Slot(Intent):
    slotId: Id
    facilityId: Id
    startsAt: Annotated[str, Field(min_length=1, max_length=40)]
    endsAt: Annotated[str, Field(min_length=1, max_length=40)]
    modality: Modality | None = None


class CoordinatedItem(Intent):
    requirementId: Id
    examinerId: Id
    slot: Slot


class Outreach(Intent):
    attemptedAt: Annotated[str, Field(max_length=40)] | None = None
    voicemail: Literal["left", "unavailable"] | None = None


class Location(Intent):
    city: Label | None = None
    stateCode: Annotated[str, Field(max_length=30)] | None = None
    postalCode: Annotated[str, Field(pattern=r"^\d{5}(?:-\d{4})?$")] | None = None
    latitude: Annotated[float, Field(ge=-90, le=90)] | None = None
    longitude: Annotated[float, Field(ge=-180, le=180)] | None = None


class Logistics(Intent):
    specialTransportRequired: bool
    specialTransportStatus: Literal["pending", "simulated-arranged", "not-required", "arranged"]
    consentStatus: Literal["pending", "simulated-recorded", "not-required", "approved", "declined"]
    vaPreapprovalStatus: Literal["pending", "simulated-recorded", "not-required", "approved"]
    note: Note


class Attestation(Intent):
    versionId: Id
    confirmed: bool
    draftRevision: Annotated[int, Field(ge=1)]


class Finding(Intent):
    title: Label
    sectionReference: Label
    issueCategory: Literal[
        "missing-required-field",
        "incomplete-rationale",
        "form-version",
        "signature-readiness",
        "evidence-consistency",
        "attachment",
        "clinical-contradiction",
        "missing-evidence",
        "missing-signature",
        "forbidden-content",
        "diagnostic-gap",
        "safety-24h",
        "ace-remarks",
        "credentials",
        "advisory",
    ]
    severity: Literal["blocking", "review", "advisory"]
    comment: Note


class NewRework(Intent):
    originalEsrId: Id
    affectedContentionIds: Ids
    reworkCategory: Literal["insufficient", "clarification", "both"]
    vaSpecialInstructions: Note
    previousPackageId: Id | None = None
    reworkRequestKey: Id | None = None


class ReworkDecision(Intent):
    route: Literal[
        "report-correction",
        "additional-exam",
        "additional-exam-deferred",
        "technical-delivery-issue",
        "pending-clarification",
    ]
    assessmentNote: Note
    deficiencyCategory: Deficiency | None = None
    responsibleStage: Stage | None = None
    correctiveAction: Note | None = None
    clarificationRequestNote: Note | None = None


class RootCause(Intent):
    deficiencyCategory: Deficiency | None = None
    responsibleStage: Stage | None = None
    correctiveAction: Note | None = None
    resolutionOutcome: (
        Literal["pending", "resolved-accepted", "rework-again", "deferred"] | None
    ) = None


# The minimum arity preserves optional arguments and JSON nulls sent by existing clients.
SCHEMAS = {
    "recordIntakeReceipt": (1, Id, Note | None),
    "reviewIntakeException": (3, Id, Literal["resolved", "escalated", "excluded", "identity-verified"], Note),
    "completeDocumentProcessing": (1, Id),
    "validateIntake": (1, Id),
    "updateDocumentCategory": (2, Id, Label, Id | None),
    "saveTriageDraft": (2, Id, TriagePlan),
    "approveTriagePlan": (2, Id, TriagePlan),
    "requestTriageClarification": (2, Id, Note),
    "resumeTriageReview": (2, Id, Note),
    "authorizeTriageAce": (2, Id, Note),
    "escalateDistressAlert": (2, Id, Note),
    "recordOutreach": (5, Id, Id, Channel, OutreachOutcome, Note, Outreach | None),
    "holdAppointment": (3, Id | Ids, Id, Slot),
    "holdCoordinatedAppointments": (
        1,
        Annotated[list[CoordinatedItem], Field(min_length=1, max_length=12)],
    ),
    "confirmAppointment": (1, Id, Note | None),
    "setSchedulingDistanceLimit": (1, Annotated[int, Field(ge=1, le=500)]),
    "recordAppointmentLogistics": (2, Id, Logistics),
    "verifyVeteranLocation": (2, Id, Location),
    "cancelAppointment": (2, Id, Note),
    "saveDBQDraft": (2, Id, Values),
    "validateDBQ": (1, Id),
    "reviewDiagnostic": (1, Id),
    "recordDiagnosticResult": (3, Id, Note, Note, Literal["abnormal", "critical"] | None),
    "completeClinicalReview": (2, Id, Attestation),
    "recordExamEncounter": (2, Id, Note),
    "recordDiagnosticException": (3, Id, Label, Note),
    "resubmitCorrection": (2, Id, Values),
    "returnClinicalToScheduling": (1, Id, Note | None),
    "requestCorrection": (2, Id, Note),
    "addQAFinding": (2, Id, Finding),
    "resolveQAFinding": (2, Id, Note),
    "approveQAReview": (1, Id, Note | None, bool | None),
    "runQAChecklist": (1, Id),
    "ensureResultsPackage": (1, Id),
    "validateResultsPackage": (1, Id),
    "prepareResultsPackage": (1, Id),
    "createReconciliationTask": (2, Id, Note),
    "completeReconciliationTask": (2, Id, Note),
    "recordDeliveryReview": (2, Id, Note),
    "simulatePackageTransmission": (1, Id),
    "recordSimulatedPackageResponse": (
        3,
        Id,
        Literal["accepted", "report-fix", "new-exam-requested"],
        Note,
        Id | None,
    ),
    "recordSimulatedContentionCancellation": (3, Id, Id, Note),
    "uploadContentionDocuments": (2, Id, Ids, bool | None),
    "sendContentionRap": (2, Id, Ids, bool | None),
    "createLinkedReworkESR": (1, NewRework),
    "assessReworkESR": (2, Id, ReworkDecision),
    "updateReworkRootCause": (2, Id, RootCause),
    "closeESR": (2, Id, Note),
    "decideInsight": (2, Id, Literal["accepted-for-human-review", "rejected", "dismissed"]),
}
_ADAPTERS = {
    key: (arity, tuple(TypeAdapter(t) for t in types)) for key, (arity, *types) in SCHEMAS.items()
}


def parse_arguments(action: str, args: list) -> list:
    schema = _ADAPTERS.get(action)
    if action == "recordOutreach" and len(args) == 4:
        schema = (4, _LEGACY_OUTREACH)
    if action == "completeClinicalReview" and len(args) == 2 and isinstance(args[1], dict):
        if args[1].get("confirmed") is not True:
            raise SecurityRejection(
                422, "workflow_invalid_attestation", "Explicit confirmation is required."
            )
    if not schema or not schema[0] <= len(args) <= len(schema[1]):
        raise SecurityRejection(
            422, "workflow_invalid_arguments", "Invalid arguments for this workflow action."
        )
    try:
        return [
            adapter.dump_python(adapter.validate_python(value, strict=True), exclude_none=True)
            for adapter, value in zip(schema[1], args, strict=False)
        ]
    except ValidationError:
        raise SecurityRejection(
            422, "workflow_invalid_arguments", "Invalid arguments for this workflow action."
        ) from None


_LEGACY_OUTREACH = tuple(TypeAdapter(t) for t in (Id, Channel, OutreachOutcome, Note))
_PRIMARY = {
    **dict.fromkeys(
        (
            "recordIntakeReceipt",
            "completeDocumentProcessing",
            "validateIntake",
            "verifyVeteranLocation",
            "recordSimulatedContentionCancellation",
            "ensureResultsPackage",
            "assessReworkESR",
            "closeESR",
        ),
        "esrsById",
    ),
    **dict.fromkeys(
        (
            "saveTriageDraft",
            "approveTriagePlan",
            "requestTriageClarification",
            "resumeTriageReview",
            "authorizeTriageAce",
            "escalateDistressAlert",
        ),
        "contentionsById",
    ),
    **dict.fromkeys(
        ("confirmAppointment", "cancelAppointment", "recordAppointmentLogistics"),
        "appointmentsById",
    ),
    **dict.fromkeys(
        (
            "saveDBQDraft",
            "validateDBQ",
            "recordExamEncounter",
            "completeClinicalReview",
            "resubmitCorrection",
        ),
        "dbqsById",
    ),
    **dict.fromkeys(
        ("reviewDiagnostic", "recordDiagnosticResult", "recordDiagnosticException"),
        "diagnosticOrdersById",
    ),
    **dict.fromkeys(("requestCorrection", "resolveQAFinding"), "qaFindingsById"),
    **dict.fromkeys(("addQAFinding", "approveQAReview", "runQAChecklist"), "qaReviewsById"),
    **dict.fromkeys(
        (
            "validateResultsPackage",
            "prepareResultsPackage",
            "recordDeliveryReview",
            "simulatePackageTransmission",
            "recordSimulatedPackageResponse",
            "uploadContentionDocuments",
            "sendContentionRap",
            "createReconciliationTask",
        ),
        "resultsPackagesById",
    ),
    "reviewIntakeException": "intakeExceptionsById",
    "updateDocumentCategory": "evidenceDocumentsById",
    "completeReconciliationTask": "deliveryEventsById",
    "updateReworkRootCause": "reworkAnalyticsById",
    "decideInsight": "aiInsightsById",
}


def owner_of(state: dict, collection: str, key: str) -> str:
    item = (state.get(collection) or {}).get(key)
    if not isinstance(item, dict):
        raise PublicError(404, "Workflow record not found.")
    owner = key if collection == "esrsById" else item.get("esrId")
    if not owner or owner not in (state.get("esrsById") or {}):
        raise PublicError(404, "Workflow record not found.")
    return owner


def resolve_command_scope(state: dict, action: str, args: list) -> set[str]:
    if action == "setSchedulingDistanceLimit":
        return set()
    related = []
    if action == "holdAppointment":
        ids = args[0] if isinstance(args[0], list) else [args[0]]
        related = [("examinationRequirementsById", key) for key in ids]
    elif action == "holdCoordinatedAppointments":
        related = [("examinationRequirementsById", item["requirementId"]) for item in args[0]]
    elif action == "recordOutreach":
        if len(args) == 4:
            related = [("appointmentsById", args[0])]
        else:
            related = [("esrsById", args[0]), ("appointmentsById", args[1])]
    elif action == "returnClinicalToScheduling":
        collection = (
            "examinationsById" if args[0] in state.get("examinationsById", {}) else "dbqsById"
        )
        related = [(collection, args[0])]
    elif action == "createLinkedReworkESR":
        data = args[0]
        related = [("esrsById", data["originalEsrId"])]
        related.extend(("contentionsById", key) for key in data["affectedContentionIds"])
        if data.get("previousPackageId"):
            related.append(("resultsPackagesById", data["previousPackageId"]))
    else:
        related = [
            (
                _PRIMARY[action],
                args[0].split("::", 1)[0] if action == "updateDocumentCategory" else args[0],
            )
        ]
        if action == "recordSimulatedContentionCancellation":
            related.append(("contentionsById", args[1]))
        elif action in {"uploadContentionDocuments", "sendContentionRap"}:
            related.extend(("contentionsById", key) for key in args[1])
        elif action == "recordSimulatedPackageResponse":
            collection = {"report-fix": "dbqsById", "new-exam-requested": "contentionsById"}.get(
                args[1]
            )
            target = args[3] if len(args) > 3 else None
            if bool(collection) != bool(target):
                raise PublicError(422, "Select the record affected by this delivery response.")
            if collection:
                related.append((collection, target))
    targets = {owner_of(state, collection, key) for collection, key in related}
    if len(targets) != 1:
        raise PublicError(404, "Workflow record not found for this case.")
    if action == "verifyVeteranLocation":
        veteran = state["esrsById"][args[0]].get("veteranId")
        targets.update(
            key
            for key, esr in state["esrsById"].items()
            if veteran and esr.get("veteranId") == veteran
        )
    return targets
