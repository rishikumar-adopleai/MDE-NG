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
  # Non-verified section updated to secondary_llm
  self.assertEqual(retried["sections"][1]["classificationSource"],"secondary_llm")
  self.assertFalse(retried["aiUnavailable"])
