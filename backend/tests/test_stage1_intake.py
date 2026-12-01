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
