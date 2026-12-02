"""Opt-in PostgreSQL privilege, pool, and lease tests. Always use disposable databases."""

import hashlib
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from app.models import (
    CaseAccessGrant,
    CaseOrganization,
    DocumentOriginal,
    Organization,
    OutboxJob,
    StaffOrganizationMembership,
    Stage3TimeSlot,
)
from app.security.errors import PublicError
from app.services.job_leases import claim_next, lock_job
from app.services.scheduling import _change_slot
from scripts.postgresql.disposable import disposable_url
from sqlalchemy import create_engine, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker


def urls():
    if os.environ.get("MDE8B_POSTGRES_DISPOSABLE") != "true":
        raise unittest.SkipTest("No approved disposable PostgreSQL environment.")
    result = [
        disposable_url(os.environ[name])
        for name in (
            "MDE8B_POSTGRES_OWNER_URL",
            "MDE8B_POSTGRES_RUNTIME_URL",
            "MDE8B_POSTGRES_EVIDENCE_URL",
        )
    ]
    if len({(url.host, url.port, url.database) for url in result}) != 1:
        raise ValueError("All test roles must use the same disposable database.")
    if len({url.username for url in result}) != 3 or any(not url.username for url in result):
        raise ValueError("Use distinct owner, runtime and evidence login roles.")
    return result


class PostgreSQLIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        owner, runtime, evidence = urls()
        cls.owner = create_engine(owner, hide_parameters=True)
        cls.runtime = create_engine(runtime, hide_parameters=True)
        cls.evidence = create_engine(evidence, pool_size=1, max_overflow=0, hide_parameters=True)
        for engine in (cls.owner, cls.runtime, cls.evidence):
            cls.addClassCleanup(engine.dispose)
        with cls.owner.connect() as db:
            revision = db.scalar(text("SELECT version_num FROM public.alembic_version"))
            if revision != "20261202_0005":
                raise RuntimeError("Migrate the disposable PostgreSQL workspace before testing.")

        cls.marker = uuid4().hex
        cls.orgs = ["a-" + cls.marker, "b-" + cls.marker]
        cls.actor = "staff-" + cls.marker[:20]
        cls.cases = ["case-" + label for label in cls.orgs]
        cls.docs = ["doc-" + label for label in cls.orgs]
        session = sessionmaker(cls.owner)
        with session.begin() as db:
            db.add_all(
                [Organization(organization_id=org, name="Synthetic fixture") for org in cls.orgs]
            )
            db.flush()
            db.add_all(
                [
                    CaseOrganization(esr_id=case, organization_id=org, assigned_by="fixture")
                    for case, org in zip(cls.cases, cls.orgs, strict=True)
                ]
            )
            db.flush()
            db.add(StaffOrganizationMembership(account_id=cls.actor, organization_id=cls.orgs[0]))
            db.add(
                CaseAccessGrant(
                    account_id=cls.actor,
                    organization_id=cls.orgs[0],
                    esr_id=cls.cases[0],
                    granted_by="fixture",
                )
            )
            for key, case, org in zip(cls.docs, cls.cases, cls.orgs, strict=True):
                contents = b"Synthetic evidence"
                db.add(
                    DocumentOriginal(
                        document_id=key,
                        esr_id=case,
                        organization_id=org,
                        uploaded_by="fixture",
                        display_filename="fixture.txt",
                        file_format=".txt",
                        size=len(contents),
                        sha256=hashlib.sha256(contents).hexdigest(),
                        content=contents,
                        scan_status="clean",
                        scanner_engine="fixture",
                        scanner_signatures="fixture",
                        policy_version="synthetic",
                    )
                )

    def test_connections_are_tls_and_runtime_is_read_only(self):
        with self.runtime.connect() as db:
            self.assertTrue(
                db.scalar(text("SELECT ssl FROM pg_catalog.pg_stat_ssl WHERE pid=pg_backend_pid()"))
            )
            self.assertFalse(
                db.scalar(
                    text(
                        "SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls "
                        "FROM pg_catalog.pg_roles WHERE rolname=current_user"
                    )
                )
            )
            self.assertTrue(db.scalar(text("SELECT pg_has_role('mde8b_runtime','MEMBER')")))
            self.assertFalse(
                db.scalar(
                    text(
                        "SELECT has_table_privilege('public.security_document_originals','SELECT')"
                    )
                )
            )
            self.assertFalse(db.scalar(text("SELECT has_schema_privilege('public','CREATE')")))
            self.assertFalse(
                db.scalar(
                    text("SELECT has_table_privilege('public.workspace_snapshots','TRUNCATE')")
                )
            )
            self.assertFalse(
                db.scalar(text("SELECT has_table_privilege('public.workspace_snapshots','UPDATE')"))
            )

    def test_evidence_policy_requires_valid_context_and_pool_clears_it(self):
        query = text("SELECT document_id FROM public.security_document_originals")
        set_context = text(
            "SELECT set_config('mde.actor', :actor, true), "
            "set_config('mde.esr', :case, true), "
            "set_config('mde.organization', :organization, true)"
        )
        with self.evidence.begin() as db:
            self.assertEqual(db.execute(query).all(), [])
            db.execute(
                set_context,
                {"actor": self.actor, "case": self.cases[0], "organization": self.orgs[0]},
            )
            self.assertEqual(db.execute(query).scalars().all(), [self.docs[0]])
        with self.evidence.connect() as db:
            self.assertEqual(db.execute(query).all(), [])
            db.execute(
                set_context,
                {"actor": self.actor, "case": self.cases[1], "organization": self.orgs[1]},
            )
            self.assertEqual(db.execute(query).all(), [])
            db.rollback()
            self.assertEqual(db.execute(query).all(), [])
        for statement in (
            "UPDATE public.security_document_originals SET scan_status='rejected' WHERE false",
            "DELETE FROM public.security_document_originals WHERE false",
            "INSERT INTO public.security_document_originals(document_id) SELECT 'none' WHERE false",
        ):
            with self.evidence.begin() as db, self.assertRaises(DBAPIError):
                try:
                    db.execute(text(statement))
                finally:
                    db.rollback()

    def test_postgresql_immutable_original_and_lease_contention(self):
        with self.owner.begin() as db, self.assertRaises(DBAPIError):
            try:
                db.execute(
                    update(DocumentOriginal)
                    .where(DocumentOriginal.document_id == self.docs[0])
                    .values(content=b"replacement")
                )
            finally:
                db.rollback()

        sessions = sessionmaker(self.owner)
        task = f"fixture-{self.marker}"
        with sessions.begin() as db:
            db.add(OutboxJob(task_name=task))

        def claim(_):
            with sessions.begin() as db:
                return claim_next(db, (task,))

        with ThreadPoolExecutor(max_workers=2) as pool:
            (winner,) = [item for item in pool.map(claim, range(2)) if item]
        with sessions.begin() as db:
            job = lock_job(db, winner[0], winner[2])
            self.assertIsNotNone(job)
            job.status = "completed"
        with sessions.begin() as db:
            self.assertIsNone(lock_job(db, winner[0], winner[2]))

    def test_competing_slot_reservation_and_confirmation(self):
        sessions = sessionmaker(self.owner)
        slot_id = f"slot-{self.marker}"
        with sessions.begin() as db:
            db.add(
                Stage3TimeSlot(
                    slot_id=slot_id,
                    examiner_id="synthetic-examiner",
                    facility_id="synthetic-facility",
                    starts_at="2027-01-04T13:00:00Z",
                    ends_at="2027-01-04T14:00:00Z",
                    modality="in-person",
                )
            )
        def compete(previous, outcome, both_read):
            try:
                with sessions.begin() as db:
                    slot = db.get(Stage3TimeSlot, slot_id)
                    self.assertEqual(slot.slot_status, previous)
                    both_read.wait()
                    _change_slot(db, slot, previous, outcome)
                return 200
            except PublicError as exc:
                return exc.status_code

        for previous, outcome in (("available", "held"), ("held", "booked")):
            both_read = Barrier(2, timeout=10)
            with ThreadPoolExecutor(max_workers=2) as pool:
                attempts = [pool.submit(compete, previous, outcome, both_read) for _ in range(2)]
                self.assertCountEqual([attempt.result() for attempt in attempts], [200, 409])
            with sessions() as db:
                self.assertEqual(db.get(Stage3TimeSlot, slot_id).slot_status, outcome)
