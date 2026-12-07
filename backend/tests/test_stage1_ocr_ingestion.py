"""Unit tests for Stage 1 multi-format & hybrid native + local Tesseract OCR ingestion."""

from __future__ import annotations

import hashlib
import io
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pymupdf
from PIL import Image, ImageDraw
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MDE_STATE_PATH", "/tmp/mde_test_state_stage1_ocr.json")

from app.core.database import Base
from app.models import WorkspaceSnapshot
from app.security.documents import policy
from app.services import intake_store
from app.services.intake_processing import process_document


def _make_text_image_bytes(text: str, fmt: str = "PNG") -> bytes:
    img = Image.new("RGB", (1400, 360), color="white")
    draw = ImageDraw.Draw(img)
    y = 40
    for line in text.splitlines():
        draw.text((40, y), line, fill="black")
        y += 38
    buf = io.BytesIO()
    save_fmt = "JPEG" if fmt.upper() in {"JPG", "JPEG"} else fmt.upper()
    img.save(buf, format=save_fmt)
    return buf.getvalue()


def _make_digital_pdf_bytes(pages_text: list[str]) -> bytes:
    doc = pymupdf.open()
    for txt in pages_text:
        page = doc.new_page()
        page.insert_text((50, 72), txt, fontsize=12)
    return doc.tobytes()


def _make_scanned_pdf_bytes(image_pages: list[bytes]) -> bytes:
    doc = pymupdf.open()
    for img_bytes in image_pages:
        page = doc.new_page(width=612, height=792)
        page.insert_image(pymupdf.Rect(36, 36, 576, 360), stream=img_bytes)
    return doc.tobytes()


def test_digital_pdf_uses_native_extraction():
    pdf_bytes = _make_digital_pdf_bytes([
        "VA OUTPATIENT CLINIC NOTE\nDate of Service: 2026-02-15\nAssessment: Right knee strain ICD-10 M25.561.",
    ])
    res = process_document("digital_note.pdf", pdf_bytes, local_only=True)
    assert res["pageCount"] == 1
    assert res["unreadablePages"] == 0
    assert res["extractionMethod"] == "native"
    assert res["ocrApplied"] is False
    assert res["allPages"][0]["extractionMethod"] == "native"
    assert "Right knee strain" in res["allPages"][0]["text"]
    assert res["sourceHash"] == hashlib.sha256(pdf_bytes).hexdigest()


def test_scanned_pdf_and_mixed_hybrid_pdf_ocr_fallback():
    img_bytes = _make_text_image_bytes(
        "VA OUTPATIENT CLINIC NOTE\nDate of Service: 2026-03-01\nDiagnosis: Bilateral tinnitus H93.13.",
        fmt="PNG",
    )
    scanned_pdf = _make_scanned_pdf_bytes([img_bytes])
    res_ocr = process_document("scanned_note.pdf", scanned_pdf, local_only=True)
    assert res_ocr["pageCount"] == 1
    assert res_ocr["extractionMethod"] == "ocr"
    assert res_ocr["ocrApplied"] is True
    assert res_ocr["unreadablePages"] == 0
    assert res_ocr["allPages"][0]["extractionMethod"] == "ocr"
    assert "OUTPATIENT" in res_ocr["allPages"][0]["text"].upper() or "TINNITUS" in res_ocr["allPages"][0]["text"].upper()

    # Mixed PDF: page 1 digital native, page 2 image-only scanned
    mixed_doc = pymupdf.open()
    p1 = mixed_doc.new_page()
    p1.insert_text((50, 72), "VA MEDICAL RECORD\nDate: 2026-03-02\nPatient has chronic low back pain M54.5.", fontsize=12)
    p2 = mixed_doc.new_page(width=612, height=792)
    p2.insert_image(pymupdf.Rect(36, 36, 576, 360), stream=img_bytes)
    mixed_pdf = mixed_doc.tobytes()

    from time import monotonic

    started = monotonic()
    res_hybrid = process_document("mixed_efolder.pdf", mixed_pdf, local_only=True)
    assert monotonic() - started < 30  # Below the isolated extraction wall-clock cap.
    assert [s["extractionMethod"] for s in res_hybrid["sections"]] in (["hybrid"], ["native", "ocr"])
    assert res_hybrid["pageCount"] == 2
    assert res_hybrid["extractionMethod"] == "hybrid"
    assert res_hybrid["ocrApplied"] is True
    assert res_hybrid["allPages"][0]["extractionMethod"] == "native"
    assert res_hybrid["allPages"][1]["extractionMethod"] == "ocr"


def test_standalone_png_jpg_and_webp_validation_and_ocr():
    text = "LABORATORY REPORT\nDate: 2026-03-04\nHemoglobin A1c 7.2 percent."
    for ext, fmt, mime in (("scan.png", "PNG", "image/png"), ("scan.jpg", "JPEG", "image/jpeg")):
        raw = _make_text_image_bytes(text, fmt=fmt)
        assert policy.validate_document(ext, raw, mime) == "." + ext.rsplit(".", 1)[-1]
        res = process_document(ext, raw, local_only=True)
        assert res["pageCount"] == 1
        assert res["extractionMethod"] == "ocr"
        assert res["ocrApplied"] is True
        assert res["unreadablePages"] == 0
        assert res["sourceHash"] == hashlib.sha256(raw).hexdigest()
        assert len(res["allPages"][0]["text"]) >= 10
        assert not res["sections"][0]["actionRequired"]

    webp_raw = _make_text_image_bytes(text, fmt="WEBP")
    assert policy.validate_document("scan.webp", webp_raw, "image/webp") == ".webp"


def test_blank_unreadable_image_triggers_action_required_exception():
    blank = Image.new("RGB", (600, 300), color="white")
    buf = io.BytesIO()
    blank.save(buf, format="PNG")
    res = process_document("blank_scan.png", buf.getvalue(), local_only=True)
    assert res["pageCount"] == 1
    assert res["unreadablePages"] == 1
    assert "OCR_TEXT_EMPTY" in res["reasonCodes"]
    assert res["sections"][0]["actionRequired"] is True


def test_database_persistence_of_all_pages_in_isolated_sqlite(tmp_path):
    db_file = tmp_path / "stage1_ocr_test.sqlite3"
    engine = create_engine(f"sqlite:///{db_file}", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    img_bytes = _make_text_image_bytes("SERVICE TREATMENT RECORD\nDate: 2025-11-12\nRight knee flexion 90 degrees.", fmt="PNG")
    res = process_document("str_scan.png", img_bytes, local_only=True)

    state = {
        "revision": 1,
        "veteransById": {"vet-1": {"id": "vet-1", "displayName": "Test Claimant"}},
        "esrsById": {
            "esr-1": {
                "id": "esr-1",
                "veteranId": "vet-1",
                "evidenceDocumentIds": [],
                "contentionIds": [],
                "intakeStatus": "in-progress",
                "priority": "routine",
            }
        },
        "evidenceDocumentsById": {},
        "contentionsById": {},
        "intakeExceptionsById": {},
        "workItemsById": {},
        "activitiesById": {},
    }
    with SessionLocal() as db:
        from app.models import CaseOrganization, Organization
        from app.security.documents.storage import inspect_original

        db.add(Organization(organization_id="org-test", name="Test Org", active=1))
        db.add(CaseOrganization(esr_id="esr-1", organization_id="org-test", assigned_by="test-admin"))
        db.flush()

        inspection = inspect_original("str_scan.png", img_bytes, "image/png", synthetic=True)
        with patch("app.services.triage.invalidate_stale_triage_plans"), patch("app.services.qa_rules.invalidate_stale_qa_reviews"):
            doc_id = intake_store.queue_document(
                db, state, state["esrsById"]["esr-1"], "str_scan.png", img_bytes,
                "2026-03-05T10:00:00Z", actor_id="intake-staff", inspection=inspection,
            )
        doc = state["evidenceDocumentsById"][doc_id]
        doc["processing"] = {
            "status": "indexed",
            "summary": res["summary"],
            "allPages": res["allPages"],
            "sources": res["excerpts"],
            "extractionMethod": res["extractionMethod"],
            "ocrApplied": res["ocrApplied"],
            "ocrConfidence": res["ocrConfidence"],
        }
        db.add(WorkspaceSnapshot(id="test-ws", revision=1, state=state))
        db.commit()

    with SessionLocal() as db:
        loaded = db.get(WorkspaceSnapshot, "test-ws")
        assert loaded is not None
        persisted_proc = loaded.state["evidenceDocumentsById"][doc_id]["processing"]
        assert persisted_proc["extractionMethod"] == "ocr"
        assert persisted_proc["ocrApplied"] is True
        assert len(persisted_proc["allPages"]) == 1
        assert persisted_proc["allPages"][0]["extractionMethod"] == "ocr"
        assert len(persisted_proc["allPages"][0]["text"]) >= 10


def test_dynamic_ocr_budget_scaling_and_corrupt_upload_rejection():
    from app.security.documents.budget import compute_ocr_timeout_seconds
    from app.security.errors import SecurityRejection
    import pytest

    assert compute_ocr_timeout_seconds(0) == 15.0
    assert compute_ocr_timeout_seconds(20) == 85.0
    assert compute_ocr_timeout_seconds(40) == 155.0
    assert compute_ocr_timeout_seconds(200) == 300.0

    # Corrupt PDF must be rejected immediately at Phase 1 upload validation
    with pytest.raises(SecurityRejection):
        policy.validate_document("corrupt.pdf", b"not-a-real-pdf-header", "application/pdf")


def test_scanned_upload_defers_identity_verification_until_phase2_ocr(tmp_path):
    db_file = tmp_path / "stage1_two_phase.sqlite3"
    engine = create_engine(f"sqlite:///{db_file}", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    img_bytes = _make_text_image_bytes(
        "VA OUTPATIENT CLINIC NOTE\nPatient: Jordan Taylor\nAssessment: Right knee strain.",
        fmt="PNG",
    )
    state = {
        "revision": 1,
        "veteransById": {"vet-1": {"id": "vet-1", "displayName": "Jordan Taylor"}},
        "esrsById": {
            "esr-1": {
                "id": "esr-1",
                "veteranId": "vet-1",
                "evidenceDocumentIds": [],
                "contentionIds": [],
                "intakeStatus": "in-progress",
                "priority": "routine",
            }
        },
        "evidenceDocumentsById": {},
        "contentionsById": {},
        "intakeExceptionsById": {},
        "workItemsById": {},
        "activitiesById": {},
    }
    with SessionLocal() as db:
        from app.models import CaseOrganization, Organization
        from app.security.documents.storage import inspect_original

        db.add(Organization(organization_id="org-test", name="Test Org", active=1))
        db.add(CaseOrganization(esr_id="esr-1", organization_id="org-test", assigned_by="test-admin"))
        db.flush()

        # Phase 1: fast queue sets ocrPending=True without blocking on OCR
        inspection = inspect_original("scanned_visit.png", img_bytes, "image/png", synthetic=True)
        with patch("app.services.triage.invalidate_stale_triage_plans"), patch("app.services.qa_rules.invalidate_stale_qa_reviews"):
            doc_id = intake_store.queue_document(
                db, state, state["esrsById"]["esr-1"], "scanned_visit.png", img_bytes,
                "2026-03-06T10:00:00Z", actor_id="intake-staff", inspection=inspection,
            )
        assert state["evidenceDocumentsById"][doc_id]["processing"]["status"] == "queued"
        assert state["evidenceDocumentsById"][doc_id]["processing"]["ocrPending"] is True

    # Phase 2: worker runs OCR and verifies claimant identity
    res = process_document("scanned_visit.png", img_bytes, expected_claimant="Jordan Taylor", local_only=True)
    assert res["extractionMethod"] == "ocr"
    assert res["quality"]["claimantMatch"] == "aligned"
