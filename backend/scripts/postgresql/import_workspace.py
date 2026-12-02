"""Copy a verified synthetic workspace to an empty, migrated disposable PostgreSQL database."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import gettempdir

from app.models import Base
from scripts.database_recovery import RecoveryError, inspect_database, read_only
from scripts.postgresql.disposable import disposable_url
from sqlalchemy import JSON, DateTime, create_engine, func, select, text
from sqlalchemy.exc import SQLAlchemyError

HEAD = "20261202_0006"
PARENTS = ("security_organizations", "security_case_organizations")


def converted(row, table):
    values = dict(zip(table.columns.keys(), row, strict=True))
    for column in table.columns:
        raw = values[column.name]
        if raw is not None and isinstance(column.type, DateTime):
            instant = datetime.fromisoformat(raw)
            if instant.utcoffset() is None:
                instant = instant.replace(
                    tzinfo=UTC
                )  # SQLAlchemy SQLite writes UTC without the offset.
            values[column.name] = instant.astimezone(UTC)
        elif raw is not None and isinstance(column.type, JSON):
            values[column.name] = json.loads(raw)
    return values


def table_rows(source, table):
    # Names come exclusively from application metadata and never from user input.
    fields = ", ".join(f'"{column.name}"' for column in table.columns)
    return source.execute(f'SELECT {fields} FROM "{table.name}"')


def copy_workspace(source, connectable) -> dict:
    from app.security.audit.storage import LEDGER_TABLES
    from app.security.audit.verification import verify_stream

    report = {}
    tables = Base.metadata.tables
    ledger = {table.name for table in LEDGER_TABLES}
    order = (*PARENTS, *(name for name in tables if name not in PARENTS and name not in ledger))
    with connectable.begin() as target:
        if target.scalar(text("SELECT version_num FROM public.alembic_version")) != HEAD:
            raise RecoveryError("Migrate the empty target to the supported head first.")
        table_names = ", ".join(f'public."{name}"' for name in order)
        target.execute(text(f"LOCK TABLE {table_names} IN SHARE ROW EXCLUSIVE MODE"))
        target.execute(text(
            "LOCK TABLE public.audit_chain_head, public.audit_chain_entries "
            "IN SHARE ROW EXCLUSIVE MODE"
        ))
        for name in order:
            if target.scalar(select(func.count()).select_from(tables[name])):
                raise RecoveryError("The target contains application records.")
        for name in order:
            table = tables[name]
            cursor = table_rows(source, table)
            count = 0
            while batch := cursor.fetchmany(25):
                target.execute(table.insert(), [converted(row, table) for row in batch])
                count += len(batch)
            if target.scalar(select(func.count()).select_from(table)) != count:
                raise RecoveryError("A copied table differs from its source.")
            report[name] = count
        def target_execute(sql, values):
            return target.execute(text(sql), values)

        if verify_stream(target_execute, "workspace")["sequence"]:
            raise RecoveryError("The target already contains audit history.")
        source_head = verify_stream(source.execute, "workspace")
        entry_table = tables["audit_chain_entries"]
        entries = table_rows(source, entry_table)
        while batch := entries.fetchmany(25):
            target.execute(entry_table.insert(), [converted(row, entry_table) for row in batch])
        target.execute(text(
            "UPDATE audit_chain_head SET sequence=:sequence, digest=:digest WHERE id='ledger'"
        ), {"sequence": source_head["sequence"], "digest": source_head["digest"]})
        if verify_stream(target_execute, "workspace") != source_head:
            raise RecoveryError("Imported audit history does not match the verified source.")
        report["audit_chain_entries"] = source_head["sequence"]
        target.execute(
            text(
                "SELECT setval(pg_get_serial_sequence('public.audit_events', 'sequence'), "
                "COALESCE(MAX(sequence), 1), COUNT(*) > 0) FROM public.audit_events"
            )
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--execute", action="store_true", help="Default is source validation only")
    parser.add_argument("--quiesced-synthetic", action="store_true", required=True)
    args = parser.parse_args()
    if not args.workspace.resolve().is_relative_to(Path(gettempdir()).resolve()):
        parser.error("Use a disposable synthetic copy under the system temporary directory.")
    try:
        with closing(read_only(args.workspace)) as source:
            source.execute("BEGIN")
            report, _ = inspect_database(source, account=False)
            engine = None
            try:
                if args.execute:
                    if report["migrationHead"] != HEAD:
                        raise RecoveryError("Migrate the disposable source copy before transfer.")
                    url = disposable_url(os.environ["MDE8B_POSTGRES_OWNER_URL"])
                    engine = create_engine(
                        url, hide_parameters=True, connect_args={"connect_timeout": 5}
                    )
                    report["copiedTables"] = copy_workspace(source, engine)
            finally:
                if engine is not None:
                    engine.dispose()
    except (KeyError, OSError, RecoveryError, sqlite3.DatabaseError, SQLAlchemyError, ValueError):
        parser.exit(1, "Workspace transfer validation failed. No record values were emitted.\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
