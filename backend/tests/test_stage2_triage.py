"""Unit tests for Stage 2 Medical Triage upgrades (deterministic brief, citations, retry, VA rules, safety alerts)."""

from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MDE_STATE_PATH", "/tmp/mde_test_state_stage2_triage.json")

from app.services import triage, triage_pipeline, va_rules
from app.services.clinical_nlp import extract_facts_for_document
from app.services.intake_store import record


def _make_base_state(
    *,
    rad_offset_days: int | None = None,
    special_instructions: str = "",
    doc_text: str = "",
    doc_title: str = "Service Treatment Record",
    doc_category: str = "STR",
    contention_title: str = "Right knee strain",
    requested_dbqs: list[str] | None = None,
    preferred_examiner_sex: str = "",
    ace_auth_ref: str = "",
) -> tuple[dict, str, str, str]:
    now = "2026-12-01T10:00:00Z"
    vet_id = "vet-1"
    esr_id = "esr-1"
    cid = "cnt-1"
    doc_id = "doc-1"

    vet: dict = {
        **record(vet_id, now),
        "displayName": "Jordan Taylor",
        "initials": "JT",
        "serviceGroup": "Army",
    }
    if preferred_examiner_sex:
        vet["preferredExaminerSex"] = preferred_examiner_sex

    esr: dict = {
        **record(esr_id, now),
        "veteranId": vet_id,
        "intakeStatus": "ready-for-triage",
        "priority": "routine",
        "specialInstructions": special_instructions,
        "evidenceDocumentIds": [doc_id],
        "contentionIds": [cid],
        "examManagement": {"program": "Compensation & Pension"},
    }
    if rad_offset_days is not None:
        esr["releaseFromActiveDutyDate"] = (date.today() + timedelta(days=rad_offset_days)).isoformat()

    doc = {
        **record(doc_id, now),
        "esrId": esr_id,
        "title": doc_title,
        "category": doc_category,
        "classificationStatus": "verified",
        "isExcluded": False,
        "pageCount": 2,
        "processing": {
            "status": "completed",
            "allPages": [
                {"page": 1, "text": doc_text or "2026-01-15 Right knee flexion 95 degrees with painful motion. ICD-10: M25.561."},
                {"page": 2, "text": "Follow-up orthopedic note confirming stability."},
            ],
        },
    }

    cnt: dict = {
        **record(cid, now),
        "esrId": esr_id,
        "title": contention_title,
        "status": "awaiting-review",
        "requestedDbqNames": requested_dbqs if requested_dbqs is not None else ["DBQ Knee and Lower Leg Conditions"],
        "evidenceDocumentIds": [doc_id],
        "examinationRequirementIds": [],
    }
    if ace_auth_ref:
        cnt["aceAuthorizationReference"] = ace_auth_ref

    state = {
        "revision": 1,
        "veteransById": {vet_id: vet},
        "esrsById": {esr_id: esr},
        "evidenceDocumentsById": {doc_id: doc},
        "contentionsById": {cid: cnt},
        "clinicalFactsById": {},
        "triageDossiersByEsrId": {},
        "examinationRequirementsById": {},
        "dbqsById": {},
        "diagnosticOrdersById": {},
        "workItemsById": {},
        "activitiesById": {},
        "appointmentsById": {},
        "qaReviewsById": {},
        "auditEvents": [],
    }
    return state, esr_id, cid, doc_id


def test_deterministic_offline_brief_populates_structured_content():
    state, esr_id, cid, _ = _make_base_state(
        doc_text="2026-01-15 Right knee flexion 95 degrees, painful motion 90 degrees. Diagnosis M25.561.",
    )
    dossier = triage_pipeline.run_triage_pipeline_for_state(state, esr_id, allow_llm=False, force=True)
    assert dossier is not None
    packet = dossier["contentionsById"][cid]
    assert packet["dossierSource"] == "deterministic_fallback"
    assert packet["summaryProvider"] == "local"
    summary = packet["aiSummary"]
    assert summary.strip() != ""
    assert "Service Treatment Record · p. 1" in packet["citations"]
    assert "flexion" in summary.lower() or "m25.561" in summary.lower()


def test_citation_validation_rejects_ungrounded_stage1_pages(monkeypatch):
    state, esr_id, cid, _ = _make_base_state()
    docs = list(state["evidenceDocumentsById"].values())

    verified = triage_pipeline._filter_valid_stage1_citations(
        [
            "Service Treatment Record · p. 1",
            "Service Treatment Record · p. 99",
            "Fabricated Document · p. 1",
            "Not a citation",
        ],
        docs,
    )
    assert verified == ["Service Treatment Record · p. 1"]

    # Also verify node_generate_ai_dossier rejects ungrounded citations returned by LLM
    mock_summary = triage_pipeline.CaseMedicalSummary(
        caseOverview="Overview with ungrounded citation.",
        citationLabels=["Service Treatment Record · p. 99", "Service Treatment Record · p. 1"],
        contentions=[
            triage_pipeline.ContentionNarrative(
                contentionId=cid,
                clinicalSummary="AI summary for right knee strain.",
                citationLabels=["Fabricated Doc · p. 5", "Service Treatment Record · p. 2"],
            )
        ],
    )
    monkeypatch.setattr(
        triage_pipeline,
        "run_guarded_triage_llm",
        lambda *_args, **_kwargs: (mock_summary, "azure-openai", False, {"provider": "azure-openai", "router": {}}),
    )

    dossier = triage_pipeline.run_triage_pipeline_for_state(state, esr_id, allow_llm=True, force=True)
    assert dossier["caseCitations"] == ["Service Treatment Record · p. 1"]
    assert dossier["contentionsById"][cid]["citations"] == ["Service Treatment Record · p. 2"]
    assert dossier["contentionsById"][cid]["dossierSource"] == "primary_llm"


def test_retry_ai_summary_is_non_destructive(monkeypatch):
    state, esr_id, cid, _ = _make_base_state()
    # First run offline -> deterministic_fallback
    triage_pipeline.run_triage_pipeline_for_state(state, esr_id, allow_llm=False, force=True)
    # Staff saves a draft and rationale on the contention
    state["contentionsById"][cid]["triageDraft"] = {
        "examCode": "knee",
        "modality": "in-person",
        "dbqs": ["DBQ Knee and Lower Leg Conditions"],
        "diagnostics": [],
        "rationale": "Staff saved rationale must survive retry.",
    }
    state["contentionsById"][cid]["reviewerRationale"] = "Staff saved rationale must survive retry."
    state["contentionsById"][cid]["status"] = "in-review"

    mock_summary = triage_pipeline.CaseMedicalSummary(
        caseOverview="AI overview after retry.",
        citationLabels=["Service Treatment Record · p. 1"],
        contentions=[
            triage_pipeline.ContentionNarrative(
                contentionId=cid,
                clinicalSummary="Recovered secondary AI clinical summary.",
                citationLabels=["Service Treatment Record · p. 1"],
            )
        ],
    )
    monkeypatch.setattr(
        triage_pipeline,
        "run_guarded_triage_llm",
        lambda *_args, **_kwargs: (
            mock_summary,
            "secondary-gemini",
            False,
            {"provider": "secondary-gemini", "router": {"failoverTriggered": True}},
        ),
    )

    updated = triage_pipeline.retry_triage_ai_summaries_for_esr(state, esr_id)
    assert updated is not None
    packet = updated["contentionsById"][cid]
    assert packet["aiSummary"] == "Recovered secondary AI clinical summary."
    assert packet["dossierSource"] == "secondary_llm"
    # Saved draft, rationale, and status must remain untouched
    assert state["contentionsById"][cid]["triageDraft"]["rationale"] == "Staff saved rationale must survive retry."
    assert state["contentionsById"][cid]["reviewerRationale"] == "Staff saved rationale must survive retry."
    assert state["contentionsById"][cid]["status"] == "in-review"


def test_bdd_ides_rad_and_tera_pre_discharge_rules():
    # Pre-discharge BDD (RAD +30 days) with DD Form 2807-1 and current-service TERA
    state, esr_id, cid, _ = _make_base_state(
        rad_offset_days=30,
        special_instructions="BDD pre-discharge claim. TERA medical opinion requested for current service.",
        doc_title="DD Form 2807-1 Report of Medical History",
        doc_text="2026-02-01 Separation Health Assessment self-reported knee pain.",
        contention_title="General Medical Separation Health Assessment",
        requested_dbqs=["Separation Health Assessment DBQ"],
    )
    esr = state["esrsById"][esr_id]
    vet = state["veteransById"]["vet-1"]
    docs = list(state["evidenceDocumentsById"].values())
    cnt = state["contentionsById"][cid]

    flags = va_rules.detect_claim_programs(esr, vet, [cnt], documents=docs)
    assert flags["isBddIdes"] is True
    assert flags["radStatus"] == "pre-discharge"
    assert flags["hasDd2807"] is True
    assert flags["teraPreDischargeException"] is True
    rules_text = " ".join(n["rule"] + " " + n["text"] for n in flags["programNotices"])
    assert "Separation Health Assessment (SHA) DBQ" in rules_text
    assert "DD Form 2807-1" in rules_text
    assert "MDEO pre-discharge TERA exception" in rules_text

    # Past RAD (-10 days) -> no longer pre-discharge, General Medical C&P allowed
    esr["releaseFromActiveDutyDate"] = (date.today() - timedelta(days=10)).isoformat()
    past_flags = va_rules.detect_claim_programs(esr, vet, [cnt], documents=docs)
    assert past_flags["radStatus"] == "post-discharge"
    assert past_flags["bddRecommendedAssessment"] == "General Medical DBQ"


def test_mst_5502_locks_examiner_sex_preference_into_requirement():
    state, esr_id, cid, _ = _make_base_state(
        special_instructions="Claimant reported military sexual trauma (MST) under P.L. 116-315 § 5502.",
        doc_text="2025-11-10 Behavioral health note documenting PTSD symptoms following military sexual trauma.",
        contention_title="PTSD secondary to military sexual trauma",
        requested_dbqs=["Mental Disorders DBQ"],
        preferred_examiner_sex="female",
    )
    triage_pipeline.run_triage_pipeline_for_state(state, esr_id, allow_llm=False, force=True)

    triage.apply_triage_command(
        state,
        "approveTriagePlan",
        [
            cid,
            {
                "examCode": "mental",
                "modality": "in-person",
                "dbqs": ["Mental Disorders DBQ"],
                "diagnostics": [],
                "rationale": "Approved in-person mental health exam with claimant examiner sex preference.",
            },
        ],
        actor="Dr. Reviewer",
    )
    reqs = list(state["examinationRequirementsById"].values())
    assert len(reqs) == 1
    req = reqs[0]
    assert req["preferredExaminerSex"] == "female"
    assert req["examinerSexPreferenceLocked"] is True
    assert req["statutoryAuthority"] == "P.L. 116-315 § 5502"


def test_ace_blocked_without_dated_objective_measurements():
    state, esr_id, cid, _ = _make_base_state(
        doc_text="Undated subjective complaint of knee soreness without range of motion measurements.",
        ace_auth_ref="ACE-AUTH-001",
    )
    triage_pipeline.run_triage_pipeline_for_state(state, esr_id, allow_llm=False, force=True)
    dossier = state["triageDossiersByEsrId"][esr_id]
    assert dossier["contentionsById"][cid]["rulesEval"]["aceEligible"] is False

    with pytest.raises(HTTPException) as exc_info:
        triage.apply_triage_command(
            state,
            "approveTriagePlan",
            [
                cid,
                {
                    "examCode": "knee",
                    "modality": "ace-records-review",
                    "dbqs": ["DBQ Knee and Lower Leg Conditions"],
                    "diagnostics": [],
                    "rationale": "Attempting ACE without dated objective measurements.",
                },
            ],
            actor="Dr. Reviewer",
        )
    assert exc_info.value.status_code == 422


def test_clinical_nlp_detects_suicide_and_ipv_distress_alerts():
    doc = {
        "id": "doc-safety",
        "title": "Behavioral Health Intake Note",
        "category": "BH",
        "processing": {
            "status": "completed",
            "allPages": [
                {"page": 1, "text": "2026-01-10 Veteran endorses suicidal ideation with plan."},
                {"page": 2, "text": "2026-01-11 Claimant reports intimate partner violence and domestic abuse at home."},
            ],
        },
    }
    result = extract_facts_for_document("esr-safety", doc)
    alerts = result["distressAlerts"]
    assert len(alerts) == 2
    categories = {a["category"] for a in alerts}
    assert "suicide-self-harm" in categories
    assert "ipv-domestic-violence" in categories
    pages = {a["pageNumber"] for a in alerts}
    assert pages == {1, 2}


def test_clinical_nlp_section_tagging_and_negation_filtering_on_conditions_and_distress():
    from app.services import clinical_nlp

    doc = {
        "id": "doc-sec-1",
        "title": "Orthopedic & Behavioral Consult",
        "category": "clinical-note",
        "processing": {
            "status": "completed",
            "allPages": [
                {
                    "page": 1,
                    "text": (
                        "HPI: 2026-02-10 Veteran reports chronic right knee pain after training.\n"
                        "Physical Exam: Right knee flexion 95 degrees with painful motion. Patient denies suicidal ideation.\n"
                        "Diagnostics: CPT 73721 MRI right knee shows medial meniscus tear.\n"
                        "Assessment: Right knee strain M25.561. Ruled out ACL tear."
                    ),
                }
            ],
        },
    }
    result = extract_facts_for_document("esr-sec", doc)
    # Negated self-harm ("Patient denies suicidal ideation.") must be excluded from active distress alerts
    assert result["distressAlerts"] == []

    facts = result["facts"]
    sections = {f["section"] for f in facts}
    assert "HPI" in sections
    assert "Physical Exam" in sections
    assert "Diagnostics" in sections
    assert "Assessment" in sections

    negated_facts = [f for f in facts if f["isNegated"]]
    assert any("ruled out acl tear" in f["rawExcerpt"].lower() for f in negated_facts)
    assert all(f["assertion"] == "negated" for f in negated_facts)

    # Also verify deterministic offline brief surfaces section + diagnostic reference
    state, esr_id, cid, doc_id = _make_base_state(
        doc_title="Orthopedic & Behavioral Consult",
        doc_text=doc["processing"]["allPages"][0]["text"],
    )
    dossier = triage_pipeline.run_triage_pipeline_for_state(state, esr_id, allow_llm=False, force=True)
    brief = dossier["contentionsById"][cid]["aiSummary"]
    assert "Active [" in brief
    assert "Attached imaging/diagnostic records for clinician review:" in brief


def test_clinical_nlp_graceful_fallback_when_models_unavailable(monkeypatch):
    from app.services import clinical_nlp

    monkeypatch.setattr(
        clinical_nlp,
        "_NLP_RUNTIME",
        {"nlp": None, "engine": "deterministic", "scispacy_model": None, "has_linker": False},
    )
    doc = {
        "id": "doc-fallback",
        "title": "Primary Care Progress Note",
        "category": "clinical-note",
        "processing": {
            "status": "completed",
            "allPages": [
                {
                    "page": 1,
                    "text": (
                        "HPI: 2026-03-01 Veteran reports right knee pain and stiffness.\n"
                        "Physical Exam: Right knee flexion 100 degrees, BP 128/82.\n"
                        "Assessment: Denied suicidal ideation. No evidence of fracture."
                    ),
                }
            ],
        },
    }
    result = extract_facts_for_document("esr-fallback", doc)
    assert result["distressAlerts"] == []
    facts = result["facts"]
    assert len(facts) >= 2
    assert all(f["nlpEngine"] == "deterministic" for f in facts)
    assert any(f["section"] == "HPI" for f in facts)
    assert any(f["section"] == "Physical Exam" and f["measurements"].get("bloodPressure") == "128/82" for f in facts)
    assert any(f["isNegated"] and f["assertion"] == "negated" for f in facts)


def test_unseen_condition_discovery_via_entities_diag_code_and_dbq(monkeypatch):
    from app.services import clinical_nlp

    # Simulate scispaCy entity + abbreviation output for a rare condition outside built-in crosswalks
    monkeypatch.setattr(
        clinical_nlp,
        "_analyze_page_with_nlp",
        lambda _text: {
            "engine": "scispacy+medspacy",
            "sections": [(0, 200, "Assessment")],
            "entities": [
                {
                    "start": 12,
                    "end": 30,
                    "text": "Ulcerative colitis",
                    "label": "DISEASE",
                    "is_negated": False,
                    "is_historical": False,
                    "is_hypothetical": False,
                    "is_family": False,
                    "is_uncertain": False,
                    "section": "Assessment",
                    "cuis": [],
                }
            ],
            "abbreviations": [{"short": "UC", "long": "ulcerative colitis"}],
        },
    )
    doc = {
        "id": "doc-rare",
        "title": "GI Consult Note",
        "category": "clinical-note",
        "processing": {
            "status": "completed",
            "allPages": [{"page": 1, "text": "Assessment: Ulcerative colitis (UC) flare with K51.90."}],
        },
    }
    extracted = extract_facts_for_document("esr-rare", doc)
    fact = extracted["facts"][0]
    assert "ulcerative" in fact["conceptTokens"]
    assert "colitis" in fact["conceptTokens"]

    contention = {
        "id": "cnt-rare",
        "esrId": "esr-rare",
        "title": "Bowel disorder",
        "diagnosticCode": "K51.90",
        "requestedDbqNames": ["Intestinal Conditions Ulcerative Colitis DBQ"],
    }
    retrieval = clinical_nlp.search_relevant_evidence("esr-rare", contention, [doc], extracted["facts"])
    assert len(retrieval["matchedFacts"]) == 1
    assert retrieval["matchedFacts"][0]["id"] == fact["id"]


def test_clause_scoped_negation_keeps_active_symptom_present():
    doc = {
        "id": "doc-clause",
        "title": "Urgent Care Note",
        "category": "clinical-note",
        "processing": {
            "status": "completed",
            "allPages": [
                {
                    "page": 1,
                    "text": "HPI: Veteran denies suicidal ideation, but reports severe right knee pain.",
                }
            ],
        },
    }
    result = extract_facts_for_document("esr-clause", doc)
    assert result["distressAlerts"] == []
    facts = result["facts"]
    active = [f for f in facts if not f["isNegated"]]
    assert any("right knee pain" in f["rawExcerpt"].lower() and f["assertion"] == "present" and f["isNegated"] is False for f in active)


def test_extract_codes_filters_non_icd_tokens():
    from app.services import clinical_nlp

    codes = clinical_nlp.extract_codes(
        "Takes Vitamin B12 daily and flew on C130. Assessment: K51.90, M54.5, G43.909, and ICD: M16."
    )
    icd_codes = {c["code"] for c in codes if c["system"] == "ICD-10-CM"}
    assert "B12" not in icd_codes
    assert "C130" not in icd_codes
    assert {"K51.90", "M54.5", "G43.909", "M16"}.issubset(icd_codes)


def test_uniform_lab_fact_metadata_and_repeated_line_offsets():
    doc = {
        "id": "doc-lab-meta",
        "title": "Lab & Progress Note",
        "category": "laboratory",
        "processing": {
            "status": "completed",
            "allPages": [
                {
                    "page": 1,
                    "text": (
                        "HPI: Veteran reports chronic right knee pain.\n"
                        "Assessment: Veteran reports chronic right knee pain."
                    ),
                }
            ],
        },
        "extractedData": {
            "labPanels": [
                {
                    "panelName": "Comprehensive Metabolic Panel",
                    "collectionDate": "2026-03-05",
                    "results": [{"name": "Creatinine", "flag": "abnormal"}],
                }
            ]
        },
    }
    result = extract_facts_for_document("esr-lab", doc)
    facts = result["facts"]
    note_sections = [f["section"] for f in facts if f["bodyPart"] != "laboratory"]
    assert "HPI" in note_sections
    assert "Assessment" in note_sections
    lab_fact = next(f for f in facts if f["bodyPart"] == "laboratory")
    assert lab_fact["section"] == "Diagnostics"
    assert lab_fact["nlpEngine"] == "deterministic"


def test_contract_codes_abbreviations_dbq_measurements_and_pws_critical_flags():
    from app.services import clinical_nlp

    doc = {
        "id": "doc-pws",
        "title": "Specialty Consult & STR",
        "category": "clinical-note",
        "processing": {
            "status": "completed",
            "allPages": [
                {
                    "page": 1,
                    "text": (
                        "HPI: Veteran with ALS G12.21, GERD K21.9 after EGD CPT 43239, and OSA G47.33 with AHI: 28.5/hr.\n"
                        "Physical Exam: BP 186/122, LVEF 35%, FVC 68%, PTA 55 dB. Frequent flare-ups with functional loss documented.\n"
                        "Diagnostics: HbA1c 10.4%, eGFR 12, ICD-9-CM: 715.16. HIV disease B20 under 38 U.S.C. 7332."
                    ),
                }
            ],
        },
    }
    result = extract_facts_for_document("esr-pws", doc)
    facts = result["facts"]
    all_codes = {(c["system"], c["code"]) for f in facts for c in f["codes"]}
    assert ("ICD-10-CM", "G12.21") in all_codes
    assert ("ICD-10-CM", "K21.9") in all_codes
    assert ("ICD-10-CM", "G47.33") in all_codes
    assert ("CPT", "43239") in all_codes
    assert ("ICD-9-CM", "715.16") in all_codes
    assert ("ICD-10-CM", "B20") in all_codes
    assert any(f["isProtected7332"] for f in facts)

    merged_meas: dict = {}
    for f in facts:
        merged_meas.update(f["measurements"])
    assert merged_meas.get("ahiEventsPerHour") == 28.5
    assert merged_meas.get("lvefPercent") == 35.0
    assert merged_meas.get("fvcPercent") == 68.0
    assert merged_meas.get("pureToneAverageDb") == 55.0
    assert merged_meas.get("flareUpsDocumented") is True
    assert merged_meas.get("criticalFlag") is True

    # Verify expanded VA/military abbreviations
    tokens = clinical_nlp._extract_concept_tokens("als egd ahi lvef fvc pta tera shpe")
    assert {"amyotrophic", "esophagogastroduodenoscopy", "polysomnography", "ejection"} & set(tokens) or "amyotrophic" in tokens
