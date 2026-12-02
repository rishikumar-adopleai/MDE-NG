"""Validate SQLite exports and create verified backups of a quiesced synthetic database pair."""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path


class RecoveryError(Exception):
    pass


def read_only(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise RecoveryError("Source database does not exist.")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def inspect_database(db: sqlite3.Connection, *, account: bool) -> tuple[dict, str]:
    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise RecoveryError("Database integrity check failed.")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise RecoveryError("Database contains invalid foreign-key relationships.")
    digest = hashlib.sha256()
    for statement in db.iterdump():
        digest.update(statement.encode())
        digest.update(b"\n")
    from app.security.audit.storage import LEDGER_MARKER
    from app.security.audit.verification import verify_stream

    audited = db.execute("PRAGMA application_id").fetchone()[0] == LEDGER_MARKER
    audit = {}
    if audited:
        audit["audit"] = verify_stream(db.execute, "account" if account else "workspace")

    if account:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version != 2:
            raise RecoveryError("Use an account store on supported schema version 2.")
        count = db.execute("SELECT count(*) FROM accounts").fetchone()[0]
        return {"schemaVersion": version, "accounts": count, **audit}, digest.hexdigest()

    originals = 0
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if "workspace_snapshots" not in tables:
        raise RecoveryError("The source does not contain a workspace snapshot table.")
    if "security_document_originals" in tables:
        for esr, org, size, expected, content in db.execute(
            "SELECT d.esr_id,c.organization_id,d.size,d.sha256,d.content "
            "FROM security_document_originals d LEFT JOIN security_case_organizations c "
            "ON d.esr_id=c.esr_id AND d.organization_id=c.organization_id"
        ):
            if (
                not esr
                or not org
                or size != len(content)
                or hashlib.sha256(content).hexdigest() != expected
            ):
                raise RecoveryError("An original has invalid ownership, size or digest.")
            originals += 1
    cases = 0
    signed = 0
    for revision, payload in db.execute("SELECT revision,state FROM workspace_snapshots"):
        state = json.loads(payload)
        if revision < 0 or not isinstance(state, dict):
            raise RecoveryError("Invalid workspace snapshot.")
        cases += len(state.get("esrsById", {}))
        for dbq_id, dbq in state.get("dbqsById", {}).items():
            version_id = dbq.get("signedVersionId")
            if not version_id:
                continue
            version = state.get("dbqVersionsById", {}).get(version_id) or {}
            if version.get("dbqId") != dbq_id:
                raise RecoveryError("A signed report has no matching version.")
            signed += 1
    head = (
        db.execute("SELECT version_num FROM alembic_version").fetchone()
        if "alembic_version" in tables
        else None
    )
    return {
        "migrationHead": head[0] if head else None,
        "cases": cases,
        "originals": originals,
        "signedReports": signed,
        **audit,
    }, digest.hexdigest()


def verify_pair(workspace: Path, accounts: Path, destination: Path | None = None) -> dict:
    if workspace.resolve() == accounts.resolve():
        raise RecoveryError("Workspace and account sources must be separate databases.")
    completed = False
    if destination is not None:
        destination.mkdir(mode=0o700)
    try:
        report = {}
        for name, source in (("workspace", workspace), ("accounts", accounts)):
            with closing(read_only(source)) as db:
                # Pin the read view through validation and backup. Quiescing both
                # writers is required to obtain a logically matched pair.
                db.execute("BEGIN")
                report[name], fingerprint = inspect_database(db, account=name == "accounts")
                if destination is not None:
                    file = destination / f"{name}.sqlite3"
                    fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    os.close(fd)
                    with closing(sqlite3.connect(file)) as copy:
                        db.backup(copy)
                        restored, restored_fingerprint = inspect_database(
                            copy,
                            account=name == "accounts",
                        )
                    if report[name] != restored or fingerprint != restored_fingerprint:
                        raise RecoveryError("The restored database did not match the source.")
        completed = True
        return report
    finally:
        if not completed and destination is not None:
            shutil.rmtree(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("accounts", type=Path)
    parser.add_argument("--destination", type=Path, help="New directory for verified backup copies")
    parser.add_argument("--quiesced-synthetic", action="store_true")
    args = parser.parse_args()
    if not args.quiesced_synthetic:
        parser.error("Confirm both sources are synthetic and both writers are stopped.")
    try:
        report = verify_pair(args.workspace, args.accounts, args.destination)
    except (OSError, sqlite3.DatabaseError, ValueError, RecoveryError):
        parser.exit(1, "Database verification failed. No diagnostic values were emitted.\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
