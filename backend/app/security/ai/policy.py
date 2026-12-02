from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class OperationPolicy:
    stage: str
    permission: str | None
    schemas: frozenset[str]
    max_input_chars: int
    max_output_tokens: int
    max_calls: int
    max_seconds: int
    publication: str


POLICY_VERSION = "mde-ai-1"
COMMON_PERMISSIONS = frozenset({"ai:review", "document:read", "privacy:model:disclose"})
OPERATIONS = MappingProxyType(
    {
        "intake.extract_document": OperationPolicy(
            "Intake",
            "document:upload",
            frozenset({"intake_review_suggestion"}),
            18_000,
            1_000,
            4,
            80,
            "classification",
        ),
        "intake.review_documents": OperationPolicy(
            "Intake",
            "document:review",
            frozenset({"stage_review"}),
            35_000,
            1_200,
            5,
            85,
            "pending-review",
        ),
        "workspace.review_stage": OperationPolicy(
            "Selected stage",
            None,
            frozenset({"stage_review"}),
            35_000,
            1_200,
            5,
            85,
            "response-only",
        ),
        "triage.prepare_dossier": OperationPolicy(
            "Medical Triage",
            "triage:prepare",
            frozenset({"triage_case_summary"}),
            100_000,
            3_500,
            20,
            180,
            "advisory-dossier",
        ),
        "triage.summarize_practice": OperationPolicy(
            "Medical Triage",
            "triage:prepare",
            frozenset({"triage_practice_summary"}),
            1_024,
            240,
            3,
            35,
            "advisory-dossier",
        ),
        "clinical.review_dbq": OperationPolicy(
            "Clinical Evaluation",
            "clinical:edit",
            frozenset({"clinical_dbq_extract", "clinical_medical_review"}),
            25_000,
            1_600,
            8,
            120,
            "editable-draft",
        ),
        "clinical.review_diagnostic": OperationPolicy(
            "Clinical Evaluation",
            "diagnostic:manage",
            frozenset({"clinical_medical_review"}),
            25_000,
            1_600,
            8,
            120,
            "editable-draft",
        ),
        "qa.audit_report": OperationPolicy(
            "Internal QA",
            "qa:review",
            frozenset({"stage5_qa_clinical_audit"}),
            100_000,
            1_200,
            24,
            180,
            "advisory-findings",
        ),
    }
)
