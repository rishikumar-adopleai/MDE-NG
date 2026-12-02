import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from app.core.config import settings
from app.models import DocumentOriginal, IdempotencyRecord, WorkspaceSnapshot
from app.security.audit.schema import Event, new_event, reference
from app.security.audit.storage import append_workspace, canonical, observe
from app.security.audit.verification import IntegrityError, verify_stream
from app.services.accounts import (
    SESSION_COOKIE,
    account_permissions,
    create_account,
    create_session,
    grant_account_permissions,
)
from app.services.intake_store import add_case
from app.services.workspace_store import WORKSPACE_ID, empty_workspace
from pydantic import ValidationError
from scripts.database_recovery import verify_pair
from sqlalchemy import text
from sqlalchemy.orm import Session

from security import test_request_security as fixture

PURPOSE = "purpose=security-incident"
TIME = "2026-12-02T12:00:00Z"


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.SecurityHttpTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.enterContext(
            patch(
                "app.core.database.SessionLocal",
                side_effect=lambda: Session(self.fixture.engine),
            )
        )
        self.client = self.fixture.client
        self.actor = self.fixture.actor

    def account_events(self):
        with closing(sqlite3.connect(settings.auth_database_path)) as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM audit_chain_entries ORDER BY sequence",
                )
            ]

    def workspace_events(self):
        with Session(self.fixture.engine) as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    text(
                        "SELECT payload FROM audit_chain_entries ORDER BY sequence",
                    )
                )
            ]

    def grant(self, permissions: set[str]):
        admin = create_account("operator@audit.invalid", fixture.PASSWORD, role="admin")
        token = create_session(admin, None)
        grant_account_permissions(token, self.actor, permissions)
        self.client.cookies.set(SESSION_COOKIE, create_session(self.actor, None, expected_epoch=1))
        return admin, token

    def seed(self):
        state = empty_workspace()
        one = add_case(state, "Synthetic Subject", ["Knee condition"], self.actor, TIME)["id"]
        two = add_case(state, "Synthetic Other", ["Other condition"], self.actor, TIME)["id"]
        with Session(self.fixture.engine) as db:
            self.fixture.assign_fixture(db, self.actor, one)
            db.add(WorkspaceSnapshot(id=WORKSPACE_ID, revision=0, state=state))
            db.commit()
        return one, two

    def test_envelope_rejects_spoofing_extras_and_unbounded_metadata(self):
        with self.assertRaises(KeyError):
            new_event("unknown", "attempt")
        sample = new_event(
            "worker.job", "lease_acquired", actor=self.actor, worker=True, role="staff"
        )
        self.assertEqual(sample.executor, "workspace-worker")
        self.assertEqual(sample.actor_ref, reference("actor", self.actor))
        self.assertTrue(sample.occurred.endswith("+00:00"))
        for altered in (
            {"password": fixture.PASSWORD},
            {"operation": "invalid\r\nlog"},
            {"actor_type": "anonymous"},
            {"count": 1_000_001},
            {"occurred": "2026-12-02T12:00:00"},
        ):
            with self.subTest(fields=list(altered)), self.assertRaises(ValidationError):
                Event.model_validate({**sample.model_dump(), **altered})

    def test_login_and_denial_link_only_verified_actors_and_exclude_request_content(self):
        spoof = "client-supplied-actor"
        headers = {**self.fixture.csrf_headers(), "X-Actor-ID": spoof}
        bad = "synthetic-secret 123-45-6789"
        path = "/api/auth/login"
        denied = self.client.post(
            path, headers=headers, json={"email": fixture.EMAIL, "password": bad}
        )
        self.assertEqual(denied.status_code, 401)
        record = self.workspace_events()[-1]
        self.assertEqual(record["event_type"], "authentication.denied")
        self.assertEqual(record["actor_type"], "anonymous")
        self.assertIsNone(record["actor_ref"])
        self.assertEqual(record["correlation"], denied.headers["X-Request-ID"])
        allowed = self.client.post(
            path,
            headers=headers,
            json={
                "email": fixture.EMAIL,
                "password": fixture.PASSWORD,
            },
        )
        self.assertEqual(allowed.status_code, 200)
        self.client.post("/api/auth/logout", headers=self.fixture.csrf_headers())
        events = self.account_events()
        login = next(event for event in events if event["operation"] == "login_succeeded")
        self.assertEqual(login["actor_ref"], reference("actor", self.actor))
        self.assertEqual(login["correlation"], allowed.headers["X-Request-ID"])
        self.assertEqual(events[-1]["operation"], "logout")
        serial = canonical(events + self.workspace_events())
        for secret in (spoof, bad, "123-45-6789", fixture.EMAIL, fixture.PASSWORD):
            self.assertNotIn(secret, serial)

    def test_case_audit_search_export_and_permission_revocation(self):
        one, two = self.seed()
        permissions = {"audit:read:clinical", "audit:export", "clinical:read", "case:read"}
        _, token = self.grant(permissions)
        path = f"/api/audit/events?{PURPOSE}&scope=case&case_id="
        self.assertEqual(self.client.get(f"/api/cases/{one}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/cases/{two}").status_code, 404)
        self.assertEqual(self.client.get(path + two).status_code, 404)
        result = self.client.get(path + one)
        self.assertEqual(result.status_code, 200)
        self.assertEqual([item["operation"] for item in result.json()["events"]], ["case_detail"])
        self.assertEqual(self.client.get(path + one + "&columns=password").status_code, 422)
        export = self.client.get(path.replace("/events?", "/export?") + one)
        self.assertEqual(export.status_code, 200)
        self.assertEqual(export.headers["cache-control"], "private, no-store")
        body = export.json()
        self.assertEqual(
            body["manifest"]["sha256"],
            sha256(canonical(body["events"]).encode("ascii")).hexdigest(),
        )
        self.assertNotIn("Synthetic Subject", export.text)
        self.assertEqual(self.workspace_events()[-1]["event_type"], "audit.export")
        grant_account_permissions(token, self.actor, {"case:read"})
        self.assertEqual(self.client.get(path + one).status_code, 401)
        self.client.cookies.set(SESSION_COOKIE, create_session(self.actor, None, expected_epoch=2))
        self.assertEqual(self.client.get(path + one).status_code, 403)

    def test_audit_persistence_failure_rolls_back_permissions_and_workflow(self):
        _, token = self.grant({"appointment:manage", "case:read"})
        with closing(sqlite3.connect(settings.auth_database_path)) as db:
            db.execute("DELETE FROM audit_chain_head")
            db.commit()
        with self.assertRaisesRegex(Exception, "Audit recording is unavailable"):
            grant_account_permissions(token, self.actor, {"audit:export"})
        self.assertEqual(account_permissions(self.actor), {"appointment:manage", "case:read"})
        with Session(self.fixture.engine) as db:
            db.add(WorkspaceSnapshot(id=WORKSPACE_ID, revision=0, state=empty_workspace()))
            db.commit()
        headers = {**self.fixture.csrf_headers(), "Idempotency-Key": str(uuid4())}
        command = {"action": "setSchedulingDistanceLimit", "args": [50], "revision": 0}
        url = "/api/workspace/commands"
        result = self.client.post(url, headers=headers, json=command)
        self.assertEqual(result.status_code, 200, result.json().get("detail"))
        self.assertEqual(self.client.post(url, headers=headers, json=command).status_code, 200)
        operations = [
            row for row in self.workspace_events() if row["event_type"] == "scheduling.committed"
        ]
        self.assertEqual(len(operations), 1)
        with self.fixture.engine.begin() as db:
            db.execute(text("DELETE FROM audit_chain_head"))
        headers["Idempotency-Key"] = str(uuid4())
        command.update(args=[75], revision=1)
        rejected = self.client.post(url, headers=headers, json=command)
        self.assertEqual(rejected.status_code, 503)
        with Session(self.fixture.engine) as db:
            self.assertEqual(db.get(WorkspaceSnapshot, WORKSPACE_ID).revision, 1)
            self.assertIsNone(db.get(IdempotencyRecord, headers["Idempotency-Key"]))

    def test_case_revocation_and_account_disablement_keep_actor_and_target_separate(self):
        one, _ = self.seed()
        admin, _ = self.grant({"case:read"})
        client = self.fixture.new_client(self.fixture.app, ip="127.0.0.2")
        self.fixture.sign_in(client, admin)
        headers = self.fixture.csrf_headers(client)
        revoke = client.delete(f"/api/auth/cases/{one}/grant/{self.actor}", headers=headers)
        self.assertEqual(revoke.status_code, 200)
        event = self.workspace_events()[-1]
        self.assertEqual(event["operation"], "case_revoked")
        self.assertEqual(event["actor_ref"], reference("actor", admin))
        self.assertEqual(event["resource_ref"], reference("resource", self.actor))
        self.assertEqual(event["esr_ref"], reference("esr", one))
        disabled = client.patch(
            f"/api/auth/accounts/{self.actor}",
            headers=headers,
            json={"active": False},
        )
        self.assertEqual(disabled.status_code, 200)
        status = self.account_events()[-1]
        self.assertEqual(status["operation"], "account_status_changed")
        self.assertEqual(status["actor_ref"], reference("actor", admin))
        self.assertEqual(status["resulting_state"], "inactive")
        self.assertEqual(self.client.get(f"/api/cases/{one}").status_code, 401)

    def test_document_upload_download_reinspection_and_integrity_denial(self):
        self.fixture.sign_in()
        headers = self.fixture.csrf_headers()
        private_text = "Synthetic medical narrative from an isolated test."
        upload = self.client.post(
            "/api/intake/esrs",
            headers=headers,
            files={"file": ("synthetic-secret-title.txt", private_text.encode())},
            data={"name": "Synthetic Person", "contentions": "Knee condition", "synthetic": "true"},
        )
        self.assertEqual(upload.status_code, 202, upload.json().get("detail"))
        esr, document_id = upload.json()["esrId"], upload.json()["documentId"]
        path = f"/api/intake/esrs/{esr}/documents/{document_id}"
        self.assertEqual(self.client.get(path + "/original").status_code, 200)
        checked = self.client.post(path + "/reinspect", headers=headers)
        self.assertEqual(checked.status_code, 200, checked.json().get("detail"))
        with Session(self.fixture.engine) as db:
            db.get(DocumentOriginal, document_id).content = b"Corrupted disposable original"
            db.commit()
        self.assertEqual(self.client.get(path + "/original").status_code, 409)
        events = self.workspace_events()
        expected = {"intake_received", "original_download", "original_reinspected"}
        self.assertTrue(expected <= {row["operation"] for row in events})
        self.assertEqual(events[-1]["reason"], "document_integrity")
        self.assertEqual(events[-1]["event_type"], "document.denied")
        for secret in (private_text, "synthetic-secret-title.txt", "Synthetic Person"):
            self.assertNotIn(secret, canonical(events))

    def test_concurrent_ordering_monitoring_backup_and_tamper_detection(self):
        def writer(number):
            with Session(self.fixture.engine) as db, db.begin():
                return append_workspace(
                    db, new_event("workflow.committed", "fixture", count=number)
                )

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sorted(pool.map(writer, range(12))), list(range(1, 13)))
        for _ in range(12):
            observe("authentication.denied", "synthetic_login_denied", anonymous=True)
        self.assertEqual(
            sum(row["event_type"] == "audit.alert" for row in self.workspace_events()), 1
        )
        source = Path(self.fixture.engine.url.database)
        with closing(sqlite3.connect(source)) as db:
            good = verify_stream(db.execute, "workspace")
            self.assertEqual(good["sequence"], 25)
            for sql in (
                "UPDATE audit_chain_entries SET payload='{}'",
                "DELETE FROM audit_chain_entries",
                "INSERT OR REPLACE INTO audit_chain_entries SELECT * FROM audit_chain_entries",
            ):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)
        with TemporaryDirectory() as directory:
            copy = Path(directory) / "backup"
            report = verify_pair(source, settings.auth_database_path, copy)
            self.assertEqual(report["workspace"]["audit"], good)
            with closing(sqlite3.connect(copy / "workspace.sqlite3")) as restored:
                checkpoint = (good["sequence"], good["digest"])
                self.assertEqual(
                    verify_stream(restored.execute, "workspace", expected_head=checkpoint)[
                        "verified"
                    ],
                    25,
                )
                with self.assertRaises(IntegrityError):
                    verify_stream(restored.execute, "workspace", expected_head=(25, "0" * 64))
                restored.execute("DROP TRIGGER audit_no_update")
                restored.execute(
                    "UPDATE audit_chain_entries SET digest=:digest WHERE sequence=5",
                    {"digest": "f" * 64},
                )
                with self.assertRaises(IntegrityError):
                    verify_stream(restored.execute, "workspace")
