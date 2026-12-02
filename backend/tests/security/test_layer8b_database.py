import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core.config import Settings
from app.core.database import Base, create_database_engine, get_db, retry_database_transaction
from app.main import create_app
from app.models import OutboxJob, ReferenceFile
from app.security.errors import PublicError, SecurityRejection
from app.security.workflow.scope import clinical_runner_state, merge_scoped_result
from app.services.job_leases import claim_next, lease_active, lock_job
from app.services.reference_store import reference_bytes
from app.services.workspace_store import empty_workspace
from fastapi.testclient import TestClient
from pydantic import ValidationError
from scripts.database_recovery import RecoveryError, verify_pair
from sqlalchemy import select
from sqlalchemy.exc import OperationalError, TimeoutError
from sqlalchemy.orm import sessionmaker

REPO = Path(__file__).resolve().parents[3]


class DatabaseBoundaryTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory)
        self.url = f"sqlite:///{self.root / 'test.sqlite3'}"

    def test_production_transport_and_secret_validation(self):
        args = dict(
            app_env="prod",
            frontend_origin="https://example.invalid",
            trusted_hosts=["example.invalid"],
            jwt_issuer="test-issuer",
            jwt_secret="fixture-long-isolated-signing-value-with-entropy-2345",
        )
        password = "sensitive-fixture-value"
        base = f"postgresql://runtime:{password}@db.example.invalid/database"
        conf = Settings(_env_file=None, database_url=base, **args)
        self.assertNotIn(password, repr(conf))
        engine = create_database_engine(conf)
        self.addCleanup(engine.dispose)
        self.assertTrue(engine.hide_parameters)
        for suffix in (
            "?sslmode=require",
            "?hostaddr=127.0.0.1",
            "?options=-c",
            "?sslmode=verify-full&sslmode=disable",
        ):
            with self.subTest(suffix=suffix), self.assertRaises(ValidationError) as caught:
                Settings(_env_file=None, database_url=base + suffix, **args)
            self.assertNotIn(password, str(caught.exception))

    def test_pool_rolls_back_and_exhaustion_is_bounded(self):
        config = Settings(
            _env_file=None,
            database_url=self.url,
            db_pool_size=1,
            db_max_overflow=0,
            db_pool_timeout_seconds=1,
        )
        engine = create_database_engine(config)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one(), 1)
            connection.execute(OutboxJob.__table__.insert().values(task_name="fixture"))
            with self.assertRaises(TimeoutError):
                engine.connect()
        with engine.connect() as reused:
            self.assertEqual(reused.execute(select(OutboxJob.id)).all(), [])

    def test_database_errors_do_not_disclose_sql_or_credentials(self):
        app = create_app()

        def unavailable():
            raise OperationalError("secret SQL", {"secret": "password"}, RuntimeError("secret URL"))
            yield

        app.dependency_overrides[get_db] = unavailable
        client = TestClient(app, base_url="http://localhost")
        self.addCleanup(client.close)
        response = client.get("/api/health")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("secret", response.text)
        self.assertIn("X-Request-ID", response.headers)

    def test_reference_path_with_sql_punctuation_is_matched_literally(self):
        engine = create_database_engine(Settings(_env_file=None, database_url=self.url))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine)
        path = PurePosixPath("synthetic/clinician's SELECT (review).pdf")
        with factory.begin() as db:
            db.add(ReferenceFile(path=str(path), content=b"exact fixture"))
            db.add(ReferenceFile(path="unrelated.pdf", content=b"separate fixture"))
        with patch("app.services.reference_store.SessionLocal", factory):
            self.assertEqual(reference_bytes(path), b"exact fixture")
            with self.assertRaises(PublicError):
                reference_bytes(path.with_suffix(".txt"))

    def test_database_only_retries_are_bounded(self):
        for code in ("40001", "40P01", "23505"):
            original = RuntimeError("fixture")
            original.sqlstate = code
            error = OperationalError("operation", {}, original)
            with (
                patch("app.core.database.sleep"),
                patch.object(self, "run", side_effect=error) as transaction,
                self.assertRaises(OperationalError),
            ):
                retry_database_transaction(transaction)
            self.assertEqual(transaction.call_count, 3 if code != "23505" else 1)

    def test_worker_claim_has_one_winner_and_stale_write_is_fenced(self):
        engine = create_database_engine(Settings(_env_file=None, database_url=self.url))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine)
        with factory.begin() as db:
            db.add(OutboxJob(id="one", task_name="fixture", payload={"safe": True}))

        def claim(_):
            with factory.begin() as db:
                return claim_next(db, ("fixture",))

        with patch("app.services.job_leases.time.time", return_value=1000):
            with ThreadPoolExecutor(max_workers=2) as workers:
                (first,) = [item for item in workers.map(claim, range(2)) if item]
            self.assertTrue(lease_active(first[2]))

        with patch("app.services.job_leases.time.time", return_value=1180):
            replacement = claim(None)
            self.assertNotEqual(first[2], replacement[2])
            with factory.begin() as db:
                self.assertIsNone(lock_job(db, "one", first[2]))
                job = lock_job(db, "one", replacement[2])
                self.assertIsNotNone(job)
                job.status = "completed"
            with factory.begin() as db:
                self.assertIsNone(lock_job(db, "one", replacement[2]))

    def test_clinical_runner_filters_foreign_records_and_rejects_id_collision(self):
        state = empty_workspace()
        state["esrsById"] = {"one": {"id": "one"}, "two": {"id": "two"}}
        state["dbqsById"] = {"one-dbq": {"esrId": "one"}, "two-dbq": {"esrId": "two"}}
        state["dbqVersionsById"] = {
            "one-rev": {"dbqId": "one-dbq"},
            "two-rev": {"dbqId": "two-dbq", "values": "private"},
        }
        compact = clinical_runner_state(state, "saveDBQDraft", {"one"})
        self.assertNotIn("two", compact["esrsById"])
        self.assertNotIn("two-rev", compact["dbqVersionsById"])
        changed = {**compact, "revision": 1, "dbqVersionsById": {"one-rev": {"values": "changed"}}}
        result = merge_scoped_result(state, compact, changed)
        self.assertEqual(result["dbqVersionsById"]["two-rev"]["values"], "private")
        changed["dbqVersionsById"]["two-rev"] = {"my": "forged"}
        with self.assertRaises(SecurityRejection):
            merge_scoped_result(state, compact, changed)


class DisposableRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.workspace = self.directory / "workspace.sqlite3"
        self.accounts = self.directory / "accounts.sqlite3"
        self.env = {
            **os.environ,
            "APP_ENV": "dev",
            "INTAKE_PROVIDER": "local",
            "DATABASE_URL": f"sqlite:///{self.workspace}",
            "AUTH_DATABASE_PATH": str(self.accounts),
        }

    def migrate(self, command, revision, *, expect_success=True):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", command, revision],
            cwd=REPO / "backend",
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if expect_success:
            self.assertEqual(result.returncode, 0, result.stderr[-1200:])
        return result

    def test_incompatible_original_schema_leaves_previous_revision_intact(self):
        self.migrate("upgrade", "20261201_0004")
        with sqlite3.connect(self.workspace) as db:
            db.execute("ALTER TABLE security_document_originals RENAME COLUMN sha256 TO retired")
        failed = self.migrate("upgrade", "head", expect_success=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("Unsupported document original schema.", failed.stderr)
        with sqlite3.connect(self.workspace) as db:
            self.assertEqual(
                db.execute("SELECT version_num FROM alembic_version").fetchone(),
                ("20261201_0004",),
            )

    def test_upgrade_existing_originals_and_restore_preserve_authorization_and_report(self):
        self.migrate("upgrade", "20261201_0004")
        content = b"Invented evidence for verification"
        state = {
            "esrsById": {"case-a": {"id": "case-a"}},
            "dbqsById": {"report": {"signedVersionId": "locked"}},
            "dbqVersionsById": {
                "locked": {"dbqId": "report", "clinicalAttestation": {"example": True}}
            },
        }
        with sqlite3.connect(self.workspace) as db:
            db.execute("INSERT INTO security_organizations VALUES (?, ?, ?)", ("org", "Fixture", 1))
            db.execute(
                "INSERT INTO security_case_organizations VALUES (?, ?, ?, ?)",
                ("case-a", "org", "fixture", "2026-12-02"),
            )
            db.execute(
                "INSERT INTO security_case_grants VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("grant", "actor", "case-a", "org", "fixture", 1, "2026-12-02"),
            )
            db.execute(
                "INSERT INTO workspace_snapshots VALUES (?, ?, ?, ?, ?)",
                ("fixture", 4, json.dumps(state), "2026-12-02", "2026-12-02"),
            )
            db.execute(
                "INSERT INTO security_document_originals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "doc",
                    "case-a",
                    "org",
                    "actor",
                    "2026-12-02",
                    "2026-12-02",
                    "fixture.txt",
                    ".txt",
                    len(content),
                    hashlib.sha256(content).hexdigest(),
                    "clean",
                    "fixture",
                    "fixture",
                    "policy",
                    content,
                ),
            )
        self.migrate("upgrade", "head")
        with sqlite3.connect(self.workspace) as db:
            for sql in (
                "UPDATE security_document_originals SET content=x'30'",
                "UPDATE security_document_originals SET organization_id='other'",
                "DELETE FROM security_document_originals",
                "INSERT OR REPLACE INTO security_document_originals "
                "SELECT * FROM security_document_originals",
                "DELETE FROM security_case_organizations",
                "UPDATE security_case_grants SET organization_id='other'",
                "INSERT INTO security_case_grants SELECT 'duplicate', account_id, esr_id, "
                "organization_id, granted_by, active, created_at FROM security_case_grants",
            ):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)
            db.execute("UPDATE security_document_originals SET scan_status='rejected'")
        with sqlite3.connect(self.accounts) as db:
            db.execute("CREATE TABLE accounts (id TEXT PRIMARY KEY)")
            db.execute("INSERT INTO accounts VALUES (?)", ("actor",))
            db.execute("PRAGMA user_version=2")
        destination = self.directory / "private-backup"
        report = verify_pair(self.workspace, self.accounts, destination)
        self.assertEqual(report["workspace"]["signedReports"], 1)
        self.assertEqual(report["workspace"]["originals"], 1)
        self.assertEqual(report["accounts"]["accounts"], 1)
        self.assertEqual(
            verify_pair(destination / "workspace.sqlite3", destination / "accounts.sqlite3"),
            report,
        )
        with self.assertRaises(FileExistsError):
            verify_pair(self.workspace, self.accounts, destination)
        self.migrate("downgrade", "20261201_0004")
        self.migrate("upgrade", "head")

    def test_dry_run_refuses_missing_source_without_creating_one(self):
        with self.assertRaises(RecoveryError):
            verify_pair(self.workspace, self.accounts)
        self.assertFalse(self.workspace.exists())
