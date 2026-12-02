from enum import StrEnum
from typing import Literal


class UserRole(StrEnum):
    VA = "va"
    STAFF = "staff"
    CLAIMANT = "claimant"
    ADMIN = "admin"


PRIMARY_ROLES = frozenset(role.value for role in UserRole)
AccountRole = Literal["va", "staff", "claimant", "admin"]

LEGACY_ROLE_PERMISSIONS = {
    "intake": frozenset({
        "case:read", "case:create", "intake:receive", "intake:validate",
        "document:read", "document:upload", "document:review", "ai:review",
    }),
    "case-builder": frozenset({
        "case:read", "triage:prepare", "triage:edit", "triage:approve",
        "document:read", "ai:review",
    }),
    "scheduler": frozenset({
        "case:read", "appointment:read", "appointment:manage",
        "appointment:confirm",
    }),
    "clinician": frozenset({
        "case:read", "clinical:read", "clinical:edit", "clinical:attest",
        "diagnostic:manage", "document:read", "ai:review",
    }),
    "qa": frozenset({
        "case:read", "clinical:read", "document:read", "qa:review",
        "qa:finding:create", "qa:finding:resolve", "qa:approve",
        "ai:review",
    }),
    "delivery": frozenset({
        "case:read", "clinical:read", "delivery:prepare",
        "delivery:validate", "delivery:reconcile", "ai:review",
    }),
    "admin": frozenset({
        "account:provision", "account:manage", "permission:manage",
        "assignment:manage",
    }),
}

WORKFLOW_PERMISSION = {
    "intake": "intake:validate",
    "case-builder": "triage:approve",
    "scheduler": "appointment:manage",
    "clinician": "clinical:edit",
    "qa": "qa:review",
    "delivery": "delivery:prepare",
    "admin": "permission:manage",
}

# Review operations are further constrained by case scope and resource
# ownership in authorization.py; this map only selects the functional grant.
STAGE_PERMISSION = {
    "Intake": "intake:validate",
    "Medical Triage": "triage:prepare",
    "Scheduling": "appointment:read",
    "Clinical Evaluation": "clinical:read",
    "Internal QA": "qa:review",
    "VA Delivery & Review": "delivery:prepare",
}

ACTION_PERMISSION = {
    "recordIntakeReceipt": "intake:receive",
    "completeDocumentProcessing": "intake:validate",
    "validateIntake": "intake:validate",
    "reviewIntakeException": "document:review",
    "updateDocumentCategory": "document:review",
    "saveTriageDraft": "triage:edit",
    "approveTriagePlan": "triage:approve",
    "requestTriageClarification": "triage:edit",
    "resumeTriageReview": "triage:edit",
    "authorizeTriageAce": "clinical:attest",
    "escalateDistressAlert": "triage:approve",
    "recordOutreach": "appointment:manage",
    "holdAppointment": "appointment:manage",
    "holdCoordinatedAppointments": "appointment:manage",
    "confirmAppointment": "appointment:confirm",
    "cancelAppointment": "appointment:manage",
    "rescheduleAppointment": "appointment:manage",
    "recordAppointmentLogistics": "appointment:manage",
    "verifyVeteranLocation": "appointment:manage",
    "saveDBQDraft": "clinical:edit",
    "completeClinicalReview": "clinical:attest",
    "validateDBQ": "clinical:edit",
    "reviewDiagnostic": "clinical:read",
    "recordDiagnosticResult": "diagnostic:manage",
    "recordDiagnosticException": "diagnostic:manage",
    "recordExamEncounter": "clinical:edit",
    "returnClinicalToScheduling": "clinical:edit",
    "resubmitCorrection": "clinical:edit",
    "requestCorrection": "qa:review",
    "addQAFinding": "qa:finding:create",
    "resolveQAFinding": "qa:finding:resolve",
    "runQAChecklist": "qa:review",
    "approveQAReview": "qa:approve",
    "ensureResultsPackage": "delivery:prepare",
    "validateResultsPackage": "delivery:validate",
    "prepareResultsPackage": "delivery:prepare",
    "createReconciliationTask": "delivery:reconcile",
    "completeReconciliationTask": "delivery:reconcile",
    "recordDeliveryReview": "delivery:reconcile",
    "simulatePackageTransmission": "delivery:submit",
    "recordSimulatedPackageResponse": "delivery:submit",
    "recordSimulatedContentionCancellation": "delivery:reconcile",
    "uploadContentionDocuments": "delivery:submit",
    "sendContentionRap": "delivery:submit",
    "createLinkedReworkESR": "delivery:reconcile",
    "assessReworkESR": "delivery:reconcile",
    "updateReworkRootCause": "delivery:reconcile",
    "closeESR": "delivery:reconcile",
    "decideInsight": "ai:review",
}

ROLE_DEFAULT_PERMISSIONS = {
    UserRole.VA: frozenset({"va:monitor", "va:review-results"}),
    UserRole.STAFF: frozenset(),
    UserRole.CLAIMANT: frozenset({
        "claimant:read-own-status", "claimant:read-own-appointment",
    }),
    UserRole.ADMIN: frozenset({
        "account:provision", "account:manage", "permission:manage",
        "assignment:manage",
    }),
}

# Permissions are grants, while the primary role controls the maximum policy
# boundary. An administrator can administer identities but never gains case
# or clinical access from the role alone.
PERMISSION_CATALOG = frozenset({
    "case:read", "case:create", "case:assign", "case:transfer", "case:close",
    "intake:receive", "intake:validate", "document:read", "document:upload",
    "document:review", "triage:prepare", "triage:edit", "triage:approve",
    "appointment:read", "appointment:manage", "appointment:confirm",
    "appointment:request-change", "clinical:read", "clinical:edit",
    "clinical:attest", "diagnostic:manage", "qa:review", "qa:finding:create",
    "qa:finding:resolve", "qa:approve", "delivery:prepare", "delivery:validate",
    "delivery:submit", "delivery:reconcile", "va:request-examination",
    "va:monitor", "va:review-results", "va:request-clarification",
    "claimant:read-own-status", "claimant:read-own-appointment",
    "claimant:confirm-appointment", "claimant:request-accommodation",
    "account:provision", "account:manage", "permission:manage",
    "assignment:manage", "ai:review",
    "privacy:export", "privacy:model:disclose",
    "audit:read:security", "audit:read:clinical", "audit:export",
})

PERMISSIONS = PERMISSION_CATALOG | frozenset(
    permission
    for bundle in (*LEGACY_ROLE_PERMISSIONS.values(), *ROLE_DEFAULT_PERMISSIONS.values())
    for permission in bundle
)

LEGACY_ROLE_NAMES = frozenset(LEGACY_ROLE_PERMISSIONS)

# These opt-in grants can only be provisioned by a local operator. They are
# deliberately outside the public permission management catalog.
WORKSPACE_MODES = ("staff", "va", "claimant")
WORKSPACE_MODE_HEADER = "X-MDE-Workspace"
STAFF_WORKSPACE_PERMISSIONS = frozenset(
    permission for permission in PERMISSIONS
    if permission.split(":")[0] in {
        "case", "intake", "document", "triage", "appointment", "clinical",
        "diagnostic", "qa", "delivery", "ai", "privacy",
    }
)


def workspace_modes(role: str, permissions: frozenset[str]) -> tuple[str, ...]:
    if role != "admin":
        return ()
    return tuple(mode for mode in WORKSPACE_MODES if f"workspace:switch:{mode}" in permissions)


def workspace_permissions(mode: str, permissions: frozenset[str]) -> frozenset[str]:
    if mode == "staff":
        return permissions & STAFF_WORKSPACE_PERMISSIONS
    return permissions & ROLE_DEFAULT_PERMISSIONS[UserRole(mode)]
