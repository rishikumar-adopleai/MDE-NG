import csv,json,sys,unittest
from pathlib import Path
from unittest.mock import patch
B=Path(__file__).resolve().parents[1]
if str(B) not in sys.path:sys.path.insert(0,str(B))
from app.services.intake_processing import DocumentProcessingError,process_document
from app.services.intake_store import queue_document
P=B/"test_package";G=P/"06_Ground_Truth"
CATEGORY_MAP={"Administrative ESR Request":"examination-requests","Service Treatment Records":"service-treatment","VA Medical Records":"va-medical-records","Private Medical Records":"private-medical-records","Laboratory Reports":"laboratory","Diagnostic Imaging":"imaging","Other Medical Documents":"diagnostic-tests","Previous DBQs":"prior-examination","Hospital / Discharge Records":"hospital-surgical","Needs Review / Uncertain":"other","Clinical Note":"va-medical-records","Needs Review":"other","VA / Clinical Note (OCR required)":"va-medical-records","Unreadable / Human Review":"other"}
class Stage1GroundTruth(unittest.TestCase):
 @classmethod
 def setUpClass(c):
  c.bounds=json.loads((G/"combined_pdf_expected_boundaries.json").read_text(encoding="utf-8"));c.exceptions=json.loads((G/"expected_exceptions.json").read_text(encoding="utf-8"));c.lab=json.loads((G/"expected_lab_extraction.json").read_text(encoding="utf-8"))
  with (G/"expected_document_categories.csv").open(encoding="utf-8-sig",newline="") as f:c.categories=list(csv.DictReader(f))
 def test_combined_pdf_splits_to_expected_boundaries(self):
  p=P/"03_Combined_PDF"/self.bounds["pdf"];r=process_document(p.name,p.read_bytes(),self.lab["patient_id"],fixture_ocr=True);self.assertEqual(r["pageCount"],self.bounds["page_count"]);self.assertEqual(len(r["sections"]),len(self.bounds["logical_segments"]))
  for actual,expected in zip(r["sections"],self.bounds["logical_segments"]):
   self.assertEqual((actual["startPage"],actual["endPage"]),(expected["start_page"],expected["end_page"]))
   if expected["expected_category"].startswith("Wrong Patient"): self.assertTrue(actual.get("wrongPatient")); continue
   if expected["expected_category"].startswith("Unreadable"): self.assertTrue(actual.get("unreadable")); continue
   self.assertEqual(actual["category"],CATEGORY_MAP[expected["expected_category"]])
 def test_corrupt_unsupported_wrong_patient_and_unreadable_exceptions(self):
  root=P/"05_Exception_Tests"
  for item in self.exceptions:
   name=item["file"]
   if name=="Mixed_Medical_Efolder_16_pages.pdf":continue
   content=(root/name).read_bytes()
   if "Corrupted" in name or "Unsupported" in name:
    with self.assertRaises(DocumentProcessingError):process_document(name,content,self.lab["patient_id"])
   elif "Wrong_Patient" in name:
    result=process_document(name,content,self.lab["patient_id"]);self.assertEqual(result["quality"]["claimantMatch"],"mismatch")
   elif "Unreadable" in name:
    result=process_document(name,content,self.lab["patient_id"]);self.assertGreater(result["unreadablePages"],0)
 def test_exact_duplicate_file_is_flagged_on_same_esr(self):
  source=P/"02_Source_Medical_Documents"/"05_laboratory_report__cbc.pdf"; duplicate=P/"05_Exception_Tests"/"Exact_Duplicate_CBC.pdf"
  state={"evidenceDocumentsById":{"existing":{"id":"existing","title":source.name,"sourceHash":__import__("hashlib").sha256(source.read_bytes()).hexdigest(),"category":"laboratory","pageCount":1,"classifiedPageCount":1}},"contentionsById":{},"intakeExceptionsById":{}}
  esr={"id":"esr-test","evidenceDocumentIds":["existing"],"contentionIds":[]}
  with patch("app.services.triage.invalidate_stale_triage_plans"),patch("app.services.qa_rules.invalidate_stale_qa_reviews"):
   added=queue_document(None,state,esr,duplicate.name,duplicate.read_bytes(),"2026-01-01T00:00:00Z",actor_id="fixture-intake-staff")
  self.assertTrue(state["evidenceDocumentsById"][added]["isDuplicate"])
  self.assertEqual(state["evidenceDocumentsById"][added]["duplicateOf"],source.name)
  self.assertTrue(any(x["kind"]=="duplicate-document" for x in state["intakeExceptionsById"].values()))
 def test_document_categories_page_counts_and_lab_extraction(self):
  for row in self.categories:
   path=P/row["file"]
   expected=row["expected_category"]
   result=process_document(path.name,path.read_bytes(),self.lab["patient_id"],fixture_ocr=True)
   if expected.startswith("Wrong Patient"):self.assertEqual(result["quality"]["claimantMatch"],"mismatch");continue
   self.assertEqual(result["category"],CATEGORY_MAP[expected],path.name)
   self.assertEqual(result["pageCount"],sum(x["endPage"]-x["startPage"]+1 for x in result["sections"]))
  path=P/"02_Source_Medical_Documents"/"05_laboratory_report__cbc.pdf"
  panels=process_document(path.name,path.read_bytes(),self.lab["patient_id"])["extractedData"]["labPanels"];text=str(panels).lower()
  for item in self.lab["tests"]:
   name=item["name"].lower()
   if name=="platelets": name="platelet"
   self.assertIn(name,text);self.assertIn(item["value"],text)

 def test_offline_header_classification_and_fact_card(self):
  from app.services.intake_processing import local_suggest
  sample=[{"page":1,"text":"DISCHARGE SUMMARY\nDate of Service: 2025-03-14\nPatient: Jordan Q Demo\nDiagnosis: ICD-10 M17.11\nNote: Patient had an MRI of the knee and blood laboratory tests ordered during inpatient stay."}]
  res=local_suggest(sample)
  self.assertEqual(res.category,"hospital-surgical")
  self.assertIn("Form/Title:",res.summary)
  self.assertIn("2025-03-14",res.summary)
  self.assertIn("M17.11",res.summary)
  self.assertIn("Pages:",res.summary)

  form_sample=[{"page":1,"text":"VA Form 21-4142\nAuthorization to Disclose Information to VA\nDate: 2025-04-01"}]
  self.assertEqual(local_suggest(form_sample).category,"authorization-consent")

 def test_offline_conservative_undersplit_and_reason_codes(self):
  dbq_pages=(
   "DISABILITY BENEFITS QUESTIONNAIRE (DBQ)\nKnee Conditions\nDate of Exam: 2025-05-01\nHistory of knee pain.\f"
   "Imaging and Lab Discussion\nMRI showed meniscus tear. Hemoglobin was checked.\f"
   "ICD-10 M23.20 CPT 29881\nExaminer Signature"
  ).encode("utf-8")
  res=process_document("knee_dbq.txt",dbq_pages,None,local_only=True)
  self.assertEqual(len(res["sections"]),1)
  self.assertEqual(res["category"],"prior-examination")
  self.assertIn("Form/Title:",res["summary"])
  self.assertFalse(res["lowConfidenceFallback"])

  ambiguous="Some unlabelled notes without any standard header or clinical table.\nJust plain observations.".encode("utf-8")
  low_res=process_document("notes.txt",ambiguous,None,local_only=True)
  self.assertEqual(low_res["category"],"other")
  self.assertTrue(low_res["lowConfidenceFallback"])
  self.assertIn("LOW_CONFIDENCE_FALLBACK",low_res["reasonCodes"])

  empty_res=process_document("blank.txt","   \n  ".encode("utf-8"),None,local_only=True)
  self.assertIn("OCR_TEXT_EMPTY",empty_res["reasonCodes"])
  self.assertEqual(empty_res["classificationSource"],"deterministic_fallback")

 def test_provenance_source_and_non_destructive_ai_retry(self):
  from app.services.intake_processing import ReviewSuggestion,retry_ai_summaries_for_document
  dbq_pages=(
   "DISABILITY BENEFITS QUESTIONNAIRE (DBQ)\nKnee Conditions\nDate of Exam: 2025-05-01\nHistory of knee pain.\f"
   "VA Form 21-4142\nAuthorization to Disclose Information\nSigned by claimant."
  ).encode("utf-8")
  offline=process_document("packet.txt",dbq_pages,None,local_only=True)
  self.assertEqual(offline["classificationSource"],"deterministic_fallback")
  self.assertEqual(len(offline["sections"]),2)
  # Simulate staff verifying section 1 category as "va-medical-records"
  offline["sections"][0]["category"]="va-medical-records"
  offline["sections"][0]["classificationSource"]="staff_verified"
  offline["sections"][0]["userReclassified"]=True
  orig_bounds=[(s["startPage"],s["endPage"]) for s in offline["sections"]]
  pages_map={p["page"]:p["text"] for p in offline["allPages"]}

  doc={"id":"doc-1","title":"packet.txt","category":"prior-examination","pageCount":2,"sections":offline["sections"],"processing":{"summary":offline["summary"],"aiUnavailable":True}}
  mock_sugg=ReviewSuggestion(category="prior-examination",summary="AI-generated clinical summary for section.",citation_pages=[1])
  with patch("app.services.intake_processing.azure_suggest",return_value=mock_sugg),patch("app.services.intake_processing._resolve_ai_classification_source",return_value="secondary_llm"):
   retried=retry_ai_summaries_for_document(doc,pages_map)
  # Section boundaries & page ranges preserved
  self.assertEqual([(s["startPage"],s["endPage"]) for s in retried["sections"]],orig_bounds)
  # Staff-verified category & provenance preserved while summary updated
  self.assertEqual(retried["sections"][0]["category"],"va-medical-records")
  self.assertEqual(retried["sections"][0]["classificationSource"],"staff_verified")
  self.assertEqual(retried["sections"][0]["summary"],"AI-generated clinical summary for section.")
  self.assertEqual(retried["sections"][1]["classificationSource"],"deterministic_fallback")
  self.assertEqual(retried["sections"][1]["category"],offline["sections"][1]["category"])
  self.assertEqual(retried["sections"][1]["summarySource"],"secondary_llm")
  self.assertFalse(retried["aiUnavailable"])


def test_supporting_evidence_never_creates_an_order():
    from app.api.intake import extract_metadata_from_extracted_files
    from app.agents.intake.parser import parse_exam_request
    from fastapi import HTTPException
    import pytest

    evidence = b"Requested examinations: Orthopedic examination\nContention 1: Hearing examination"
    assert extract_metadata_from_extracted_files([("attachment.txt", evidence)])["contentions"] == []
    with pytest.raises(HTTPException):
        parse_exam_request(b"<ExamSchedulingRequest><ClinicalNote/></ExamSchedulingRequest>")


def test_duplicate_lookup_requires_the_target_case_and_grant():
    from hashlib import sha256
    from app.api.intake import matching_case_document

    evidence = [("upload.txt", b"same contents")]
    doc = {"id": "original", "esrId": "first", "sourceHash": sha256(evidence[0][1]).hexdigest()}
    state = {"esrsById": {"first": {"evidenceDocumentIds": ["original"]}, "second": {"evidenceDocumentIds": []}},
             "evidenceDocumentsById": {"original": doc}}
    assert matching_case_document(state, {"second"}, "first", evidence) is None
    assert matching_case_document(state, {"first", "second"}, "second", evidence) is None
    assert matching_case_document(state, {"first"}, "first", evidence) == doc


def test_lab_results_require_evidence_and_preserve_flags():
    from app.services.intake_processing import build_fallback_fact_card, extract_structured_lab_data

    assert extract_structured_lab_data("Laboratory report. No values supplied.", "laboratory", "") == []
    text = "Laboratory report\nHemoglobin 11.2 g/dL 13.5 - 17.5\nWBC 6.8"
    panel, = extract_structured_lab_data(text, "laboratory", "")
    assert not any(panel[k] for k in ("collectionDate", "orderingProvider", "specimen"))
    rows = {r["name"]: r for r in panel["results"]}
    assert rows["Hemoglobin (Hgb)"]["flag"] == "low"
    assert rows["White Blood Cell Count (WBC)"]["flag"] == "unknown"
    assert "11.2 (low)" in build_fallback_fact_card("Laboratory report", {1: text}, [panel], [1])


def test_per_segment_continuity_and_counts():
    from app.services.intake_processing import detect_sections
    from app.services.intake_view import inventory_counts

    pages = {1: "Separation Health Assessment\nPage 1 of 2", 2: "Section II history\nOMB 1234\nPage 2 of 2",
             3: "VA Form 21-526EZ\nApplication for disability compensation\nPage 1 of 2",
             4: "Section III\nRespondent burden\nVA Form 21-526EZ\nPage 2 of 2"}
    sections = detect_sections(pages, "unrelated-name.pdf")
    assert [(s["startPage"], s["endPage"]) for s in sections] == [(1, 2), (3, 4)]
    assert sections[0]["title"] == "Separation Health Assessment"
    assert sections[1]["title"] == "VA Form 21-526EZ"
    assert sections == detect_sections(pages, "unrelated-name.pdf", conservative_offline=True)
    doc = {"id": "a", "sourceReference": "combined.pdf", "pageCount": len(pages), "sections": sections, "sourceHash": "same"}
    copy = {**doc, "id": "b", "sections": [], "isDuplicate": True}
    order = {"id": "order", "sourceReference": "order.xml", "pageCount": 1}
    inventory = inventory_counts([doc, copy, order, {**doc, "id": "excluded", "isExcluded": True}])
    assert inventory == {"totalPhysicalFiles": 3, "totalLogicalDocs": 5, "uniqueLogicalDocs": 3, "originalPdfPages": 8}


def test_quarantine_survives_generic_resolution_escalation_and_category_changes():
    import pytest
    from fastapi import HTTPException
    from app.services.intake_store import add_case, apply_intake_command, refresh_intake_work
    from app.services.intake_view import with_intake_views

    now = "2026-01-01T00:00:00Z"
    state = {k: {} for k in ("esrsById", "veteransById", "facilitiesById", "contentionsById", "evidenceDocumentsById",
                              "intakeExceptionsById", "workItemsById", "activitiesById")}
    state["revision"] = 1
    esr = add_case(state, "Case holder", [], "reviewer", now)
    doc = {"id": "doc-1", "version": 1, "esrId": esr["id"], "sourceReference": "upload.pdf", "title": "Attachment",
           "category": "other", "classificationStatus": "needs-human-review", "pageCount": 2, "classifiedPageCount": 1,
           "unreadablePageCount": 1, "quality": {"claimantMatch": "mismatch"}, "processing": {"lowConfidenceFallback": True},
           "sections": [{"sectionId": "sec-1", "startPage": 1, "category": "other", "lowConfidenceFallback": True, "wrongPatient": True}]}
    esr["evidenceDocumentIds"] = [doc["id"]]
    state["evidenceDocumentsById"][doc["id"]] = doc
    reasons = ("OCR_TEXT_EMPTY", "CLAIMANT_MISMATCH", "LOW_CONFIDENCE_FALLBACK")
    for reason in reasons:
        state["intakeExceptionsById"][reason] = {"id": reason, "version": 1, "esrId": esr["id"], "documentId": doc["id"],
                "status": "open", "reasonCode": reason, "sectionId": "sec-1", "kind": "metadata-incomplete", "title": reason}
    refresh_intake_work(state, esr["id"], now)
    def action(name, *args):
        return apply_intake_command(state, name, list(args), "reviewer")
    for reason in reasons:
        with pytest.raises(HTTPException):
            action("reviewIntakeException", reason, "resolved", "Generic note")
        action("reviewIntakeException", reason, "escalated", "Review requested")
    with patch("app.services.triage.invalidate_stale_triage_plans"), patch("app.services.qa_rules.invalidate_stale_qa_reviews"):
        action("updateDocumentCategory", doc["id"], "other")
        assert doc["classificationSource"] == "staff_verified"
        issues = state["intakeExceptionsById"]
        assert issues["LOW_CONFIDENCE_FALLBACK"]["status"] == "resolved"
        assert all(issues[k]["status"] == "escalated" for k in reasons[:2])
        action("reviewIntakeException", "CLAIMANT_MISMATCH", "identity-verified", "Checked identifiers on the signed original")
        assert doc["identityVerification"]["actor"] == "reviewer"
        assert doc["quality"]["claimantMatch"] == "aligned"
        assert issues["OCR_TEXT_EMPTY"]["status"] == "escalated"
        assert not with_intake_views(state)["intake"]["viewsByEsrId"][esr["id"]]["canValidate"]
        with pytest.raises(HTTPException):
            action("validateIntake", esr["id"])
        action("reviewIntakeException", "OCR_TEXT_EMPTY", "excluded", "Replaced unreadable source")
        assert doc["isExcluded"] and doc["id"] not in esr["evidenceDocumentIds"]


def test_retry_skips_existing_summary_and_preserves_concurrent_staff_edit():
    from app.services.intake_processing import ReviewSuggestion, merge_summary_refresh, retry_ai_summaries_for_document

    sections = [{"sectionId": str(i), "startPage": i, "endPage": i, "pages": [i], "category": "other",
                 "summary": "existing", "summarySource": source} for i, source in enumerate(
                     ["primary_llm", "deterministic_fallback", "deterministic_fallback"], 1)]
    doc = {"sections": sections, "processing": {"summary": "overall"}}
    with patch("app.services.intake_processing.azure_suggest", return_value=ReviewSuggestion(
            category="laboratory", summary="updated", citation_pages=[2])) as model:
        result = retry_ai_summaries_for_document(doc, {i: "Evidence excerpt" for i in range(1, 4)})
    assert model.call_count == 2
    sections[1]["summary"] = "edited during retry"
    sections[2].update(classificationSource="staff_verified", category="imaging")
    assert merge_summary_refresh(doc, result)
    assert [s["summary"] for s in sections] == ["existing", "edited during retry", "updated"]
    assert sections[2]["category"] == "imaging" and sections[2]["classificationSource"] == "staff_verified"

def test_model_category_wins_over_header_and_provenance_follows_selection():
    from app.services.intake_processing import ReviewSuggestion, node_classify_langchain

    result = ReviewSuggestion(category="medical-opinions", summary="A medical opinion is present.", citation_pages=[1])
    for source in ("primary_llm", "secondary_llm"):
        with patch("app.services.intake_processing.run_langchain_classification", return_value=(result, "ai", False)), patch(
                "app.services.intake_processing._resolve_ai_classification_source", return_value=source):
            classified = node_classify_langchain({"pages": {1: "Laboratory report\\nReview of historical results"},
                "sections": [{"sectionId": "sec-1", "startPage": 1, "endPage": 1, "title": "Laboratory report",
                              "category": "laboratory", "pages": [1]}]})
        assert classified["category"] == "medical-opinions"
        assert classified["sections"][0]["classificationSource"] == source
        assert classified["classification_source"] == source

def test_legacy_retry_fills_missing_parent_summary_without_creating_sections():
    from app.services.intake_processing import ReviewSuggestion, merge_summary_refresh, retry_ai_summaries_for_document
    doc = {"category": "other", "classificationSource": "staff_verified", "processing": {}}
    with patch("app.services.intake_processing.azure_suggest", return_value=ReviewSuggestion(
            category="laboratory", summary="Updated review", citation_pages=[1])):
        result = retry_ai_summaries_for_document(doc, {1: "Existing source"})
    assert merge_summary_refresh(doc, result)
    assert doc["processing"]["summary"] == "Updated review"
    assert doc["category"] == "other" and "sections" not in doc
