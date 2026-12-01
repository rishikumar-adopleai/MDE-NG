import hashlib
import io
import stat
import subprocess
import unittest
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pymupdf
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.intake.parser import parse_exam_request
from app.core.config import Settings, settings
from app.models import CaseAccessGrant, DocumentOriginal, OutboxJob
from app.security.documents.binary import inspect_binary
from app.security.documents.policy import archive_documents, decode_upload_base64, parse_xml
from app.security.documents.scanner import ScanResult, ScanStatus, _clamd
from app.security.errors import PublicError, SecurityRejection
from app.services.intake_store import process_next_job
from security import test_request_security

EXCHANGE = (
    b"<ExamSchedulingRequest><SchedulingRequestUniqueIdentifier>TEST-ESR"
    b"</SchedulingRequestUniqueIdentifier><Contention><Name>Knee condition</Name>"
    b"</Contention></ExamSchedulingRequest>"
)


def zipped(*members, compression=zipfile.ZIP_STORED):
    destination = io.BytesIO()
    with zipfile.ZipFile(destination, "w", compression=compression) as archive:
        for name, contents in members:
            archive.writestr(name, contents)
    return destination.getvalue()


def remote_navigation_pdf(*, chained: bool = False) -> bytes:
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((30, 30), "Synthetic evidence")
        page.insert_link({
            "kind": pymupdf.LINK_GOTOR,
            "from": pymupdf.Rect(30, 20, 120, 40),
            "file": "fixture.pdf",
            "page": 0,
            "to": pymupdf.Point(0, 0),
        })
        received = pdf.reload_page(page).get_links()[0]["xref"]
        target = pdf.get_new_xref()
        pdf.update_object(target, "<< /Type /Filespec /F (fixture.pdf) >>")
        action = pdf.get_new_xref()
        next_action = " /Next << /S /Named /N /NextPage >>" if chained else ""
        pdf.update_object(action, f"<< /S /GoToR /D [0 /Fit] /F {target} 0 R{next_action} >>")
        pdf.xref_set_key(received, "A", f"{action} 0 R")
        return pdf.tobytes()


class DocumentParserTests(unittest.TestCase):
    def test_xml_structural_policy(self):
        self.assertEqual(parse_exam_request(EXCHANGE).reference, "TEST-ESR")
        cases = [
            b"<malformed>",
            b'<!DOCTYPE x SYSTEM "https://example.invalid/no-network"><x/>',
            b'<!DOCTYPE x [<!ENTITY local SYSTEM "file:///unreadable-fixture">]><x>&local;</x>',
            b'<!DOCTYPE x [<!ENTITY a "aa"><!ENTITY b "&a;&a;">]><x>&b;</x>',
            b'<x xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            b'xsi:noNamespaceSchemaLocation="https://example.invalid/no-schema"/>',
            b'<x xmlns:i="http://www.w3.org/2001/XInclude"><i:include href="x"/></x>',
            b"<x>" * 41 + b"</x>" * 41,
            b"<x>" + b"z" * 16385 + b"</x>",
        ]
        for contents in cases:
            with self.subTest(contents=contents[:35]), self.assertRaises(SecurityRejection):
                parse_xml(contents)
        for invalid in (
            EXCHANGE.replace(b"<ExamSchedulingRequest>", b'<ExamSchedulingRequest xmlns="urn:other">'),
            EXCHANGE.replace(b"<ExamSchedulingRequest>", b'<ExamSchedulingRequest schemaVersion="9">'),
        ):
            with self.assertRaises(PublicError) as caught:
                parse_exam_request(invalid)
            self.assertEqual(caught.exception.status_code, 422)

    def test_zip_paths_and_member_limits(self):
        self.assertEqual(archive_documents(zipped(("fixture/text.txt", b"test"))), [
            ("text.txt", b"test"),
        ])
        for filename in ("../test.txt", "/test.txt", "C:/test.txt", "x\\..\\test.txt", "x//doc.txt"):
            with self.subTest(filename=filename), self.assertRaises(SecurityRejection):
                archive_documents(zipped((filename, b"test")))
        link = zipfile.ZipInfo("alias.txt")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        invalid_archives = [
            zipped((link, b"target")),
            zipped(("sample.txt", b"x"), ("Sample.txt", b"y")),
            zipped(("same.txt/one.txt", b"x"), ("same.txt", b"y")),
            zipped(("nested.zip", zipped(("text.txt", b"text")))),
            zipped(("text.txt", b"test"), compression=zipfile.ZIP_BZIP2),
            zipped(("text.txt", b"z" * 12000), compression=zipfile.ZIP_DEFLATED),
            zipped(*[(f"{i}.txt", b"text") for i in range(65)]),
        ]
        encrypted = bytearray(zipped(("locked.txt", b"text")))
        encrypted[6] |= 1
        encrypted[encrypted.index(b"PK\x01\x02") + 8] |= 1
        invalid_archives.append(bytes(encrypted))
        for archive in invalid_archives:
            with self.subTest(size=len(archive)), self.assertRaises(SecurityRejection):
                archive_documents(archive)
        with patch("app.security.documents.policy.MAX_BATCH_BYTES", 9):
            with self.assertRaises(SecurityRejection):
                archive_documents(zipped(("a.txt", b"12345"), ("b.txt", b"67890")))

    def test_original_base64_is_decoded_strictly(self):
        self.assertEqual(decode_upload_base64("dGVzdA=="), b"test")
        for data in ("dGVzdA==\n", "xyz?", "a" * (7 * 1024**2)):
            with self.subTest(size=len(data)), self.assertRaises(SecurityRejection):
                decode_upload_base64(data)

    def test_pdf_isolated_inspection(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((30, 30), "Synthetic fixture")
            self.assertEqual(inspect_binary(".pdf", pdf.tobytes())["pageCount"], 1)
            encrypted = pdf.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="test")
            with self.assertRaises(SecurityRejection):
                inspect_binary(".pdf", encrypted)
            pdf.embfile_add("fixture.txt", b"test")
            with self.assertRaises(SecurityRejection):
                inspect_binary(".pdf", pdf.tobytes())
        with pymupdf.open() as pdf:
            for _ in range(41):
                pdf.new_page()
            with self.assertRaises(SecurityRejection):
                inspect_binary(".pdf", pdf.tobytes())
        with pymupdf.open() as pdf:
            pdf.new_page(width=4000, height=4000)
            with self.assertRaises(SecurityRejection):
                inspect_binary(".pdf", pdf.tobytes())
        with self.assertRaises(SecurityRejection):
            inspect_binary(".pdf", b"%PDF-1.7\ntruncated")
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("fixture", 1)):
            with self.assertRaisesRegex(SecurityRejection, "time limit"):
                inspect_binary(".pdf", b"bounded fixture")

    def test_pdf_literal_metadata_does_not_trigger_action_detection(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((30, 30), "Synthetic fixture")
            pdf.set_metadata({"title": "Literal (/URI) and /OpenAction labels"})
            self.assertEqual(inspect_binary(".pdf", pdf.tobytes())["pageCount"], 1)
            page.insert_link({
                "kind": pymupdf.LINK_URI,
                "from": pymupdf.Rect(30, 20, 120, 40),
                "uri": "https://example.invalid",
            })
            with self.assertRaises(SecurityRejection) as rejected:
                inspect_binary(".pdf", pdf.tobytes())
            self.assertEqual(rejected.exception.reason, "document_pdf_active_content")

    def test_remote_navigation_is_removed_for_text_and_chained_actions_are_rejected(self):
        raw = remote_navigation_pdf()
        preview = inspect_binary(".pdf", raw, action="preview")
        self.assertTrue(preview["previewOnly"])
        self.assertIn("Synthetic evidence", preview["text"])
        self.assertTrue(inspect_binary(".pdf", raw, action="extract")["previewOnly"])
        with self.assertRaises(SecurityRejection) as rejected:
            inspect_binary(".pdf", remote_navigation_pdf(chained=True))
        self.assertEqual(rejected.exception.reason, "document_pdf_active_content")

    def test_scripted_form_has_static_text_only_in_synthetic_development(self):
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((30, 30), "Synthetic form evidence")
            action = pdf.get_new_xref()
            pdf.update_object(action, "<< /S /JavaScript /JS (void 0;) >>")
            pdf.xref_set_key(pdf.pdf_catalog(), "OpenAction", f"{action} 0 R")
            raw = pdf.tobytes()
        with patch.multiple(settings, app_env="dev", document_scanner="synthetic"):
            preview = inspect_binary(".pdf", raw, action="preview")
            self.assertTrue(preview["previewOnly"])
            self.assertIn("Synthetic form evidence", preview["text"])
        for mode, scanner in (("prod", "synthetic"), ("dev", "clamd")):
            with self.subTest(mode=mode), patch.multiple(
                settings, app_env=mode, document_scanner=scanner,
            ):
                with self.assertRaises(SecurityRejection) as rejected:
                    inspect_binary(".pdf", raw, action="preview")
                self.assertEqual(rejected.exception.reason, "document_pdf_active_content")

    def test_clamd_protocol_outcomes(self):
        now = datetime(2026, 12, 1, 12, tzinfo=UTC)
        with patch.object(settings, "document_clamd_socket", Path("/local/clamd.sock")):
            for response, expected in (
                (b"stream: OK\x00", ScanStatus.CLEAN),
                (b"stream: synthetic FOUND\x00", ScanStatus.DETECTED),
                (b"stream: size limit ERROR\x00", ScanStatus.UNSUPPORTED),
                (b"stream: unexpected ERROR\x00", ScanStatus.FAILED),
            ):
                with patch("socket.socket") as socket:
                    client = socket.return_value.__enter__.return_value
                    client.recv.side_effect = [b"ClamAV 1.4.3/435/Mon Nov 30 11:59:00 2026\x00", response]
                    self.assertEqual(_clamd(b"fixture", now).status, expected)
            with patch("socket.socket") as socket:
                client = socket.return_value.__enter__.return_value
                client.recv.return_value = b"ClamAV 1.4.3/435/Mon Nov 16 11:59:00 2026\x00"
                self.assertEqual(_clamd(b"fixture", now).status, ScanStatus.STALE)
                client.connect.side_effect = TimeoutError
                self.assertEqual(_clamd(b"fixture", now).status, ScanStatus.TIMEOUT)
                client.connect.side_effect = FileNotFoundError
                self.assertEqual(_clamd(b"fixture", now).status, ScanStatus.UNAVAILABLE)

    def test_production_rejects_test_scanning_and_legacy_eligibility(self):
        config = dict(
            app_env="prod", intake_provider="local", database_url="postgresql://example.invalid/test",
            jwt_secret="synthetic-key-for-config-tests-only-12345", jwt_issuer="issuer",
            frontend_origin="https://approved.example.invalid", trusted_hosts=["approved.example.invalid"],
        )
        self.assertEqual(Settings(_env_file=None, **config).document_scanner, "disabled")
        for invalid in ({"document_scanner": "synthetic"}, {"document_legacy_synthetic": True}):
            with self.assertRaisesRegex(ValueError, "restricted to development"):
                Settings(_env_file=None, **config, **invalid)


class DocumentRouteTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_request_security.SecurityHttpTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.client = self.fixture.client
        self.fixture.sign_in()
        self.headers = self.fixture.csrf_headers()

    def create(self, name, contents, mime=None):
        return self.client.post(
            "/api/intake/esrs",
            headers=self.headers,
            files={"file": (name, contents, mime)},
            data={"name": "Synthetic Person", "contentions": "Knee condition", "synthetic": "true"},
        )

    def original_count(self):
        with Session(self.fixture.engine) as db:
            return db.scalar(select(func.count()).select_from(DocumentOriginal))

    def test_invalid_upload_cannot_create_case_or_job(self):
        invalid = [
            ("fixture.exe", b"MZ", "application/octet-stream"),
            ("fixture.pdf", b"%PDF-1.7", "text/plain"),
            ("fixture.pdf", b"ordinary plain text", "application/pdf"),
            ("fixture.txt", b"", "text/plain"),
            ("../fixture.txt", b"plain text", "text/plain"),
            ("NUL.txt", b"plain text", "text/plain"),
            ("fixture.zip", zipped(("valid.txt", b"text"), ("missing.exe", b"MZ")), "application/zip"),
        ]
        for filename, content, mime in invalid:
            with self.subTest(filename=filename):
                response = self.create(filename, content, mime)
                self.assertEqual(response.status_code, 422)
        self.assertEqual(self.fixture.snapshot_counts(), (0, 0, 0))
        self.assertEqual(self.original_count(), 0)

    def test_scan_failure_prevents_preview_and_storage(self):
        for status in (ScanStatus.DETECTED, ScanStatus.UNAVAILABLE, ScanStatus.TIMEOUT, ScanStatus.FAILED):
            with self.subTest(status=status), patch(
                "app.security.documents.scanner.scan", return_value=ScanResult(status),
            ):
                response = self.create("fixture.txt", b"test")
                self.assertEqual(response.status_code, 422 if status == ScanStatus.DETECTED else 503)
        self.assertEqual(self.fixture.snapshot_counts(), (0, 0, 0))
        self.assertEqual(self.original_count(), 0)

    def test_batch_preview_identifies_rejected_document_without_logging_its_name(self):
        with pymupdf.open() as pdf:
            pdf.new_page()
            contents = pdf.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="test")
        with self.assertLogs("mde_ng.request_security", level="WARNING") as events:
            response = self.client.post(
                "/api/intake/esrs/inspect",
                headers=self.headers,
                files=[
                    ("files", ("first.txt", b"Ordinary text", "text/plain")),
                    ("files", ("locked-fixture.pdf", contents, "application/pdf")),
                ],
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            "locked-fixture.pdf: The PDF is encrypted. Select an unlocked copy.",
        )
        self.assertIn("document_pdf_locked", "\n".join(events.output))
        self.assertNotIn("locked-fixture.pdf", "\n".join(events.output))
        self.assertEqual(self.fixture.snapshot_counts(), (0, 0, 0))
        self.assertEqual(self.original_count(), 0)

    def test_scan_status_integrity_download_and_revocation(self):
        data = b"Synthetic evidence"
        response = self.create("fixture.txt", data)
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        doc_id, esr_id = body["documentId"], body["esrId"]
        path = f"/api/intake/esrs/{esr_id}/documents/{doc_id}/original"
        downloaded = self.client.get(path)
        self.assertEqual(downloaded.content, data)
        self.assertEqual(downloaded.headers["Content-Disposition"], "attachment; filename*=UTF-8''fixture.txt")
        self.assertEqual(downloaded.headers["Cache-Control"], "private, no-store")
        self.assertEqual(downloaded.headers["X-Content-Type-Options"], "nosniff")
        with Session(self.fixture.engine) as db:
            row = db.get(DocumentOriginal, doc_id)
            self.assertEqual(row.scan_status, "synthetic")
            self.assertEqual(row.sha256, hashlib.sha256(data).hexdigest())
            job = db.get(OutboxJob, doc_id.removeprefix("doc-"))
            self.assertNotIn("content", job.payload)
            row.content = b"x" * len(data)
            db.commit()
        self.assertEqual(self.client.get(path).status_code, 409)
        with patch("app.services.intake_store.SessionLocal", side_effect=lambda: Session(self.fixture.engine)):
            with patch("app.services.intake_store.process_document") as processor:
                self.assertTrue(process_next_job())
                processor.assert_not_called()
        with Session(self.fixture.engine) as db:
            self.assertEqual(db.get(OutboxJob, doc_id.removeprefix("doc-")).status, "blocked")
            grant = db.scalar(select(CaseAccessGrant).where(CaseAccessGrant.esr_id == esr_id))
            grant.active = False
            db.commit()
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_remote_navigation_pdf_stays_original_in_storage_and_blocks_download(self):
        data = remote_navigation_pdf()
        response = self.create("linked-example.pdf", data, "application/pdf")
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        doc_id, esr_id = body["documentId"], body["esrId"]
        path = f"/api/intake/esrs/{esr_id}/documents/{doc_id}/original"
        self.assertEqual(self.client.get(path).status_code, 409)
        with Session(self.fixture.engine) as db:
            self.assertEqual(db.get(DocumentOriginal, doc_id).content, data)

    def test_unicode_file_collision_and_exchange_rollback(self):
        path = "/api/intake/exam-management/esrs"
        duplicate = zipped(("one/café.txt", b"first"), ("two/cafe\u0301.txt", b"second"))
        response = self.create("fixture.zip", duplicate)
        self.assertEqual(response.status_code, 422)
        for extra, expected in (("bad.exe", 422), ("notes.txt", 202)):
            with self.subTest(extra=extra):
                response = self.client.post(path, headers=self.headers, files={"file": (
                    "exchange.zip", zipped(("request.xml", EXCHANGE), (extra, b"Case note")),
                    "application/zip",
                )})
                self.assertEqual(response.status_code, expected, response.text)
                self.assertEqual(self.original_count(), 2 if expected == 202 else 0)

    def test_eligible_intake_worker_uses_exact_original_with_local_provider(self):
        data = b"Synthetic evidence for the local worker."
        response = self.create("worker.txt", data)
        self.assertEqual(response.status_code, 202, response.text)
        document_id = response.json()["documentId"]
        with (
            patch.object(settings, "intake_provider", "azure-openai"),
            patch("app.services.intake_store.SessionLocal",
                  side_effect=lambda: Session(self.fixture.engine)),
            patch("app.services.intake_processing.azure_suggest") as model,
        ):
            self.assertTrue(process_next_job())
            model.assert_not_called()
        with Session(self.fixture.engine) as db:
            self.assertEqual(db.get(OutboxJob, document_id.removeprefix("doc-")).status, "completed")
            self.assertEqual(db.get(DocumentOriginal, document_id).content, data)

    def test_reinspection_blocks_download_without_replacing_the_original(self):
        data = b"Case evidence"
        created = self.create("fixture.txt", data).json()
        doc_id = created["documentId"]
        path = f"/api/intake/esrs/{created['esrId']}/documents/{doc_id}"
        with patch("app.security.documents.scanner.scan", return_value=ScanResult(ScanStatus.DETECTED)):
            self.assertEqual(self.client.post(path + "/reinspect", headers=self.headers).status_code, 422)
        self.assertEqual(self.client.get(path + "/original").status_code, 409)
        self.assertEqual(self.client.post(path + "/reinspect", headers=self.headers).status_code, 503)
        with patch.object(settings, "document_scanner", "clamd"), patch(
            "app.security.documents.scanner.scan", return_value=ScanResult(ScanStatus.CLEAN, "fixture", "42"),
        ):
            self.assertEqual(self.client.post(path + "/reinspect", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get(path + "/original").content, data)
        self.assertEqual(self.original_count(), 1)

    def test_cross_case_document_id_cannot_be_used_for_another_case(self):
        a = self.create("a.txt", b"Case A document").json()
        b = self.create("b.txt", b"Case B document").json()
        path = f"/api/intake/esrs/{a['esrId']}/documents/{b['documentId']}"
        self.assertEqual(self.client.get(path + "/original").status_code, 404)
        self.assertEqual(self.client.post(path + "/reinspect", headers=self.headers).status_code, 404)
