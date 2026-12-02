"""Minimum-necessary input and output controls for the shared model transport."""

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from uuid import uuid4

from langsmith import tracing_context

from app.security.authentication_events import auth_event
from app.security.policy import canonical_origin
from app.security.privacy import ADDRESS, CONTACT, RESTRICTED, field_key, redact_text

_SOURCE_FIELDS = {
    "intake_review_suggestion": frozenset({"page", "text"}),
    "stage_review": frozenset({"id", "label", "excerpt"}),
    "clinical_dbq_extract": frozenset({"id", "label", "excerpt"}),
    "clinical_medical_review": frozenset({"id", "label", "excerpt"}),
    "triage_case_summary": frozenset(
        {
            "contentionId",
            "contentionTitle",
            "requestedDbqs",
            "clinicalRelationships",
            "structuredFacts",
            "excerpts",
            "diagnostics",
            "candidateJson",
        }
    ),
    "stage5_qa_clinical_audit": frozenset({"sourceId", "text"}),
}
PRACTICE_TRIAGE_SCHEMA = "triage_practice_summary"
PRACTICE_TRIAGE_FIELDS = frozenset({"requestedExams", "linkedDocuments", "matchedContentions"})
_QA_FIELDS = frozenset(
    {
        "batchIndex",
        "batchTotal",
        "validSourceIds",
        "esrSummary",
        "dbqMeta",
        "contentions",
        "lockedValues",
        "deterministicScorecard",
        "eFolderExcerpts",
        "stage2Facts",
        "stage2EvidenceGaps",
    }
)
_QA_METADATA = {
    "esrSummary": frozenset({"examPathway", "programFlags"}),
    "dbqMeta": frozenset({"formType", "formVersion", "contentionIds"}),
}
_CLINICAL_NESTED_FIELDS = frozenset(
    """
    date assertion laterality measurements codes citation excerpt id documentId sourceId
    contentionId contentionIds title type sourceType category severity label text page
    pageNumber ruleId key status detail evidenceIds relevant relevantToExam isRelevant
    diagnosticCode linkedContentionIds relationshipType explanation sourceRefs
    history findings diagnoses diagnosis diagnosisOutcome diagnosisDetails reviewedRecords
    recordsReviewed rationale remarks functionalImpact normal abnormal critical confidence
    summary keyFindings condition linkedFacts formName measurement unit value operator
    modality contendedCondition relation relationship annotations recommendedAction
    formType formVersion programFlags examPathway name keywords requiresReview
    citationLabels caseOverview clinicalSummary contentions source_id sourceIds
    sourceReference isMissing isBlocking references range units labelCode
""".split()
)
_DIRECT_NAMES = frozenset(
    """
    name fullname firstname lastname middlename displayname veteranname claimantname
    examinername patientname detectedclaimantname uploadedby recordedby assignedexaminerid
    signingclinicianid veteranid esrid accountid actorid organizationid dbqid versionid
    filename sourcereference sourcehash internalprompt
""".split()
)
_REFERENCES = frozenset(
    {
        "id",
        "sourceId",
        "documentId",
        "contentionId",
        "contentionIds",
        "evidenceIds",
        "validSourceIds",
        "citation",
        "citationLabels",
        "label",
        "sourceRefs",
    }
)
_OUTPUT_REFERENCES = frozenset({
    "source_ids", "sourceIds", "citationLabels", "contentionId", "citations",
})
_UNRELATED_ID = re.compile(r"(?i)\b(?:esr|vet|claimant|doc|user|acct)-[0-9a-z][0-9a-z_-]{3,}")


class PrivacyDisclosureDenied(ValueError):
    """A fixed privacy reason suitable for a sanitized security event."""


@dataclass
class ModelScope:
    actor: str
    names: tuple[str, ...]
    aliases: dict[str, str] = field(default_factory=dict)
    namespace: str = field(default_factory=lambda: uuid4().hex)

    def reference(self, value: str) -> str:
        if value not in self.aliases:
            self.aliases[value] = f"Ref-{self.namespace}-{len(self.aliases) + 1}"
        return self.aliases[value]


_model_scope: ContextVar[ModelScope | None] = ContextVar("privacy_model_scope", default=None)


def model_case_allowed(state: dict, esr_id: str) -> bool:
    visited = set()
    while esr_id:
        esr = (state.get("esrsById") or {}).get(esr_id)
        if not esr or esr_id in visited or len(visited) >= 8:
            return False
        if esr.get("isSimulated") or esr.get("practiceScenario"):
            return False
        visited.add(esr_id)
        esr_id = esr.get("linkedOriginalEsrId") or (esr.get("reworkDetails") or {}).get(
            "originalEsrId"
        )
    return bool(visited)


def practice_triage_summary_allowed(esr: dict) -> bool:
    return (
        esr.get("isSimulated") is True
        and bool(esr.get("practiceScenario"))
        and not esr.get("linkedOriginalEsrId")
        and not (esr.get("reworkDetails") or {}).get("originalEsrId")
    )


@contextmanager
def model_privacy_scope(actor: str, state: dict):
    names = set()
    for key, fields in (
        ("veteransById", ("displayName", "fullName")),
        ("examinersById", ("displayName", "doctorName")),
    ):
        for item in (state.get(key) or {}).values():
            for field_name in fields:
                value = item.get(field_name)
                if isinstance(value, str) and 4 <= len(value) <= 150:
                    names.add(value)
    scope = ModelScope(actor, tuple(sorted(names, key=len, reverse=True)))
    token = _model_scope.set(scope)
    try:
        yield
    finally:
        _model_scope.reset(token)


def _deny(reason: str, *, output: bool = False) -> None:
    scope = _model_scope.get()
    auth_event(
        "privacy_model_output_denied" if output else "privacy_model_input_denied",
        reason,
        scope.actor if scope else None,
        outcome="failure",
    )
    from app.security.audit.storage import observe

    observe("privacy.denied", "model_output_rejected" if output else "model_input_rejected",
            reason=reason, actor=scope.actor if scope else None)
    raise PrivacyDisclosureDenied(reason)


def _model_scope_for_url(url: str, approved: list[str]) -> ModelScope:
    scope = _model_scope.get()
    if scope is None:
        _deny("missing_case_privacy_scope")
    try:
        parts = urlsplit(url)
        origin = canonical_origin(url, referer=True)
        approved_origin = (
            parts.scheme == "https"
            and origin in approved
            and not parts.username
            and not parts.password
            and not parts.query
            and not parts.fragment
        )
    except ValueError:
        approved_origin = False
    if not approved_origin:
        _deny("model_destination_unapproved")
    return scope


def _clean_string(value: str, scope: ModelScope) -> str:
    value = redact_text(value)
    for name in scope.names:
        value = re.sub(
            r"(?<!\w)" + re.escape(name) + r"(?!\w)",
            "[person redacted]",
            value,
            flags=re.IGNORECASE,
        )
    for real, alias in scope.aliases.items():
        # Embed only a registered identifier, never an unrelated identifier from a free-text note.
        if _UNRELATED_ID.fullmatch(real):
            value = value.replace(real, alias)
    return _UNRELATED_ID.sub("[identifier redacted]", value)[:16_000]


def _minimum_value(value, scope: ModelScope, key: str = ""):
    if isinstance(value, dict):
        return {
            field_name: _minimum_value(item, scope, field_name)
            for field_name, item in value.items()
            if field_name in _CLINICAL_NESTED_FIELDS
            and field_key(field_name) not in RESTRICTED | ADDRESS | CONTACT | _DIRECT_NAMES
        }
    if isinstance(value, list):
        return [_minimum_value(item, scope, key) for item in value[:256]]
    if isinstance(value, str):
        return (
            scope.reference(value)
            if key in _REFERENCES and value
            else _clean_string(value, scope)
        )
    return value


def prepare_model_input(
    url: str, approved: list[str], purpose: str, sources: list[dict]
) -> list[dict]:
    scope = _model_scope_for_url(url, approved)
    if purpose == PRACTICE_TRIAGE_SCHEMA:
        scope.aliases.clear()
        if len(sources) != 1 or not isinstance(sources[0], dict):
            _deny("model_context_shape_unapproved")
        counts = sources[0]
        if counts.keys() != PRACTICE_TRIAGE_FIELDS or any(
            type(value) is not int or not 0 <= value <= 256 for value in counts.values()
        ) or counts["matchedContentions"] > counts["requestedExams"]:
            _deny("model_context_shape_unapproved")
        return [dict(counts)]
    fields = _SOURCE_FIELDS.get(purpose)
    if not fields or not sources or len(sources) > 256:
        _deny("model_purpose_or_context_unapproved")
    scope.aliases.clear()
    result = []
    for source in sources:
        if not isinstance(source, dict) or not fields.intersection(source):
            _deny("model_context_shape_unapproved")
        entry = {}
        for key, value in source.items():
            if key not in fields or key == "text":
                continue
            # Repair sees validated structure, never a raw response string or validation input.
            if key == "candidateJson" and not isinstance(value, dict):
                continue
            if key == "diagnostics":
                value = [
                    "One or more expected clinical summary sections failed schema validation."
                ]
            entry[key] = _minimum_value(value, scope, key)
        if purpose == "stage5_qa_clinical_audit":
            try:
                raw = json.loads(source["text"])
                context = {
                    key: (
                        {
                            field_name: item[field_name]
                            for field_name in _QA_METADATA[key]
                            if field_name in item
                        }
                        if key in _QA_METADATA
                        else item
                    )
                    for key, item in raw.items()
                    if key in _QA_FIELDS
                }
            except (KeyError, ValueError, AttributeError, TypeError):
                _deny("model_context_shape_unapproved")
            entry["text"] = json.dumps(
                {key: _minimum_value(item, scope, key) for key, item in context.items()},
                ensure_ascii=False,
            )
        elif "text" in fields and isinstance(source.get("text"), str):
            entry["text"] = _clean_string(source["text"], scope)
        result.append(entry)
    if len(json.dumps(result, ensure_ascii=False).encode()) > 240_000:
        _deny("model_context_limit")
    return result


def protect_model_schema(schema: dict, purpose: str) -> dict:
    if purpose != "stage_review":
        return schema
    from copy import deepcopy

    scope = _model_scope.get()
    result = deepcopy(schema)
    items = (
        result.get("$defs", {})
        .get("ReviewPoint", {})
        .get("properties", {})
        .get("source_ids", {})
        .get("items", {})
    )
    if "enum" in items:
        items["enum"] = [
            scope.aliases[reference]
            for reference in items["enum"]
            if reference in scope.aliases
        ]
    return result


def protect_model_output(raw: str) -> str:
    scope = _model_scope.get()
    if scope is None or len(raw) > 120_000:
        _deny("model_output_size_or_scope", output=True)
    try:
        result = json.loads(raw)
    except ValueError:
        _deny("model_output_invalid_json", output=True)
    if not isinstance(result, dict):
        _deny("model_output_shape", output=True)
    reverse = {alias: original for original, alias in scope.aliases.items()}

    def validate(value, depth=0, field_name=""):
        if depth > 24:
            _deny("model_output_shape", output=True)
        if isinstance(value, dict):
            for key, item in value.items():
                if _clean_string(key, scope) != key:
                    _deny("model_output_restricted_field", output=True)
                if field_key(
                    key
                ) in RESTRICTED | ADDRESS | CONTACT | _DIRECT_NAMES and item not in ("", None):
                    _deny("model_output_restricted_field", output=True)
            return {
                key: validate(item, depth + 1, key)
                for key, item in value.items()
                if field_key(key) not in RESTRICTED | ADDRESS | CONTACT | _DIRECT_NAMES
            }
        if isinstance(value, list):
            return [validate(item, depth + 1, field_name) for item in value]
        if isinstance(value, str):
            if field_name in _OUTPUT_REFERENCES:
                if value in reverse:
                    return reverse[value]
                _deny("model_output_unissued_reference", output=True)
            if value != _clean_string(value, scope):
                _deny("model_output_sensitive_text", output=True)
        return value

    return json.dumps(validate(result), ensure_ascii=False)


def invoke_private(runnable, inputs, *, graph_state=None):
    # LangChain and LangGraph otherwise honor tracing inherited from the ambient environment.
    with tracing_context(enabled=False):
        if graph_state is not None:
            if inputs.keys() - graph_state.__annotations__.keys():
                raise ValueError("Unexpected AI graph input field.")
            return runnable.invoke(inputs, config={"recursion_limit": 12})
        return runnable.invoke(inputs)
