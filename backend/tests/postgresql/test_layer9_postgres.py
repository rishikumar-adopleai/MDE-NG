"""Opt-in audit role and ordering checks against a disposable PostgreSQL server."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor

from app.security.audit.schema import new_event
from app.security.audit.storage import append_workspace
from app.security.audit.verification import verify_stream
from scripts.postgresql.disposable import disposable_url
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session


class PostgreSQLAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("MDE9_POSTGRES_DISPOSABLE") != "true":
            raise unittest.SkipTest("No approved disposable PostgreSQL audit test environment.")
        owner, writer, reader = [
            disposable_url(os.environ[f"MDE9_POSTGRES_{role}_URL"])
            for role in ("OWNER", "WRITER", "INVESTIGATOR")
        ]
        urls = owner, writer, reader
        if len({(url.host, url.port, url.database) for url in urls}) != 1:
            raise ValueError("Use a single disposable database.")
        if len({url.username for url in urls}) != 3 or any(not url.username for url in urls):
            raise ValueError("Use distinct owner, writer and investigator logins.")
        cls.owner, cls.writer, cls.reader = [
            create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 5})
            for url in urls
        ]
        for engine in (cls.owner, cls.writer, cls.reader):
            cls.addClassCleanup(engine.dispose)
        with cls.owner.connect() as db:
            if db.scalar(text("SELECT version_num FROM alembic_version")) != "20261202_0006":
                raise ValueError("Apply the Layer 9 ledger migration before running role tests.")

    def test_restricted_read_write_and_concurrent_sequence(self):
        with self.reader.connect() as db:
            before = verify_stream(lambda sql, values: db.execute(text(sql), values), "workspace")
            self.assertFalse(
                db.scalar(
                    text(
                        "SELECT has_table_privilege('audit_chain_entries', 'INSERT,UPDATE,DELETE')"
                    )
                )
            )
        with self.writer.connect() as db:
            self.assertFalse(
                db.scalar(
                    text(
                        "SELECT has_table_privilege("
                        "'audit_chain_entries', 'UPDATE,DELETE,TRUNCATE')"
                    )
                )
            )

        def append(index):
            with Session(self.writer) as db, db.begin():
                return append_workspace(db, new_event("workflow.committed", "fixture", count=index))

        with ThreadPoolExecutor(max_workers=4) as pool:
            numbers = sorted(pool.map(append, range(8)))
        self.assertEqual(numbers, list(range(before["sequence"] + 1, before["sequence"] + 9)))
        with self.reader.connect() as db:
            result = verify_stream(lambda sql, values: db.execute(text(sql), values), "workspace")
            self.assertEqual(result["sequence"], numbers[-1])
        with self.writer.begin() as db, self.assertRaises(DBAPIError):
            try:
                db.execute(text("DELETE FROM audit_chain_entries WHERE false"))
            finally:
                db.rollback()
