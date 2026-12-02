import json
from collections.abc import Iterator

from pydantic import ValidationError

from app.security.ai.content import excerpt_texts, output_json, verify_quotations
from app.security.ai.runtime import AIPolicyDenied


def _model_for(schema_name: str):
    # Import lazily because each graph calls the shared transport.
    match schema_name:
        case "intake_review_suggestion":
            from app.services.intake_processing import ReviewSuggestion

            return ReviewSuggestion
        case "stage_review":
            from app.services.stage_ai import StageReview

            return StageReview
        case "clinical_dbq_extract":
            from app.services.clinical_pipeline import ExtractedDBQFields

            return ExtractedDBQFields
        case "clinical_medical_review":
            from app.services.clinical_pipeline import ValidationAndReviewSchema

            return ValidationAndReviewSchema
        case "triage_case_summary":
            from app.services.triage_pipeline import CaseMedicalSummary

            return CaseMedicalSummary
        case "triage_practice_summary":
            from app.services.triage_pipeline import PracticeTriageSummary

            return PracticeTriageSummary
        case "stage5_qa_clinical_audit":
            from app.services.qa_pipeline import QAAuditLLMResult

            return QAAuditLLMResult
        case _:
            raise AIPolicyDenied("ai_unknown_output_schema")


def _dicts(value) -> Iterator[dict]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _dicts(child)


def _require_citations(citations, allowed) -> None:
    if not citations or len(citations) > 24 or any(item not in allowed for item in citations):
        raise AIPolicyDenied("ai_ungrounded_citation")


def validate_completion(schema_name: str, raw: str, sources: list[dict]) -> None:
    data = output_json(raw, 60_000)
    try:
        _model_for(schema_name).model_validate(data, strict=True)
    except ValidationError as exc:
        raise AIPolicyDenied("ai_output_schema") from exc
    excerpts = excerpt_texts(sources)
    verify_quotations(data, excerpts)
    match schema_name:
        case "intake_review_suggestion":
            _require_citations(
                data["citation_pages"],
                {item.get("page") for item in sources if str(item.get("text") or "").strip()},
            )
            if not data["summary"].strip() or len(data["summary"]) > 1_000:
                raise AIPolicyDenied("ai_output_limit")
        case "stage_review":
            known = {
                item.get("id"): item["excerpt"]
                for item in sources
                if str(item.get("excerpt") or "").strip()
            }
            for point in [data["overview"], *data["review_points"]]:
                _require_citations(point["source_ids"], known)
                verify_quotations(point["text"], [known[key] for key in point["source_ids"]])
        case "clinical_dbq_extract":
            # Extraction can supply draft fields only when the uploaded text contains the value.
            corpus = [" ".join(excerpt.split()).casefold() for excerpt in excerpts]
            for key, value in data.items():
                if key == "detectedClaimantName":
                    continue  # Identity matching is performed locally.
                if value and not any(
                    " ".join(value.split()).casefold() in text for text in corpus
                ):
                    raise AIPolicyDenied("ai_unsupported_extraction")
        case "clinical_medical_review":
            allowed = {
                item.get(key)
                for item in sources
                for key in ("id", "label")
                if str(item.get("excerpt") or "").strip()
            }
            _require_citations(data.get("citations"), allowed)
        case "triage_case_summary":
            _verify_triage(data, sources)
        case "triage_practice_summary":
            if not data["summary"].strip() or len(data["summary"]) > 500:
                raise AIPolicyDenied("ai_output_limit")
        case "stage5_qa_clinical_audit":
            if len(data.get("warnings") or []) > 24:
                raise AIPolicyDenied("ai_output_limit")
            for src in sources:
                try:
                    batch = json.loads(src["text"])
                except (KeyError, ValueError) as exc:
                    raise AIPolicyDenied("ai_context_shape") from exc
                known = {
                    row.get("sourceId"): row["text"]
                    for row in _dicts(batch)
                    if isinstance(row.get("text"), str) and row["text"].strip()
                }
                for warning in data.get("warnings") or []:
                    _require_citations(warning.get("sourceIds"), known)
                    verify_quotations(warning, [known[key] for key in warning["sourceIds"]])


def _verify_triage(data: dict, sources: list[dict]) -> None:
    by_contention: dict[str, set[str]] = {}
    for source in sources:
        cid = source.get("contentionId")
        if cid:
            by_contention.setdefault(cid, set()).update(
                row["citation"]
                for row in _dicts(source)
                if isinstance(row.get("citation"), str)
                and (row.get("excerpt") or row.get("assertion"))
            )
    _require_citations(data["citationLabels"], set().union(*by_contention.values()))
    ids = set()
    for item in data["contentions"]:
        cid = item["contentionId"]
        if cid in ids or cid not in by_contention:
            raise AIPolicyDenied("ai_ungrounded_citation")
        ids.add(cid)
        _require_citations(item["citationLabels"], by_contention[cid])
