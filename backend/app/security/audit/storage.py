import json
import logging
import sqlite3
from hashlib import sha256

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Index,
    String,
    Table,
    Text,
    event,
    text,
)
from sqlalchemy.dialects.sqlite import dialect as sqlite_dialect
from sqlalchemy.schema import CreateIndex, CreateTable

from app.core.database import Base
from app.security.audit.schema import GENESIS, REGISTRY, Event, new_event, utc_now
from app.security.errors import PublicError

logger = logging.getLogger("mde_ng.audit")
LEDGER_MARKER = 0x4D444539

head = Table(
    "audit_chain_head",
    Base.metadata,
    Column("id", String(12), primary_key=True),
    Column("sequence", BigInteger, nullable=False),
    Column("digest", String(64), nullable=False),
    CheckConstraint("id = 'ledger' AND sequence >= 0", name="ck_audit_head"),
)
entries = Table(
    "audit_chain_entries",
    Base.metadata,
    Column("sequence", BigInteger, primary_key=True, autoincrement=False),
    Column("event_id", String(32), nullable=False, unique=True),
    Column("event_type", String(80), nullable=False),
    Column("recorded", String(40), nullable=False),
    Column("esr_ref", String(64)),
    Column("organization_ref", String(64)),
    Column("payload", Text, nullable=False),
    Column("predecessor", String(64), nullable=False),
    Column("digest", String(64), nullable=False),
    CheckConstraint("sequence >= 1 AND length(payload) <= 4096", name="ck_audit_entry"),
    Index("ix_audit_type_recorded", "event_type", "recorded"),
    Index("ix_audit_esr_sequence", "esr_ref", "organization_ref", "sequence"),
)
LEDGER_TABLES = (head, entries)
HEAD_SQL = "INSERT INTO audit_chain_head (id, sequence, digest) VALUES ('ledger', 0, :genesis)"
SQLITE_GUARDS = (
    """CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit_chain_entries
    BEGIN SELECT RAISE(ABORT, 'Protected audit entry'); END""",
    """CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit_chain_entries
    BEGIN SELECT RAISE(ABORT, 'Protected audit entry'); END""",
    """CREATE TRIGGER audit_no_replace BEFORE INSERT ON audit_chain_entries
    WHEN EXISTS (SELECT 1 FROM audit_chain_entries
                 WHERE event_id=NEW.event_id OR sequence=NEW.sequence)
    BEGIN SELECT RAISE(ABORT, 'Protected audit entry'); END""",
)


@event.listens_for(head, "after_create")
def _initialize_head(_table, connection, **_kwargs):
    connection.execute(text(HEAD_SQL), {"genesis": GENESIS})


@event.listens_for(entries, "after_create")
def _protect_entries(_table, connection, **_kwargs):
    if connection.dialect.name == "sqlite":
        for sql in SQLITE_GUARDS:
            connection.exec_driver_sql(sql)
        connection.exec_driver_sql(f"PRAGMA application_id={LEDGER_MARKER}")
    elif connection.dialect.name == "postgresql":
        connection.exec_driver_sql("""
            CREATE FUNCTION mde_audit_reject_write() RETURNS trigger LANGUAGE plpgsql
            SET search_path = pg_catalog AS $$
            BEGIN RAISE EXCEPTION 'Protected audit entry' USING ERRCODE = '23000';
            END $$;
        """)
        connection.exec_driver_sql("""
            CREATE TRIGGER audit_no_change BEFORE UPDATE OR DELETE OR TRUNCATE
            ON audit_chain_entries FOR EACH STATEMENT EXECUTE FUNCTION mde_audit_reject_write()
        """)


def install_account_ledger(db: sqlite3.Connection) -> None:
    declared = db.execute("PRAGMA application_id").fetchone()[0]
    if declared == LEDGER_MARKER:
        db.execute("SELECT sequence FROM audit_chain_head WHERE id='ledger'").fetchone()
        db.execute("SELECT sequence FROM audit_chain_entries LIMIT 1").fetchone()
        return
    if declared != 0:
        raise RuntimeError("Unsupported account application identifier.")
    dialect = sqlite_dialect()
    for table in LEDGER_TABLES:
        db.execute(str(CreateTable(table).compile(dialect=dialect)))
        for index in table.indexes:
            db.execute(str(CreateIndex(index).compile(dialect=dialect)))
    db.execute(HEAD_SQL, {"genesis": GENESIS})
    for sql in SQLITE_GUARDS:
        db.execute(sql)
    db.execute(f"PRAGMA application_id={LEDGER_MARKER}")


def canonical(value) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def event_digest(stream: str, sequence: int, predecessor: str, payload: dict) -> str:
    envelope = ["mde-audit-sha256-v1", stream, sequence, predecessor, payload]
    return sha256(canonical(envelope).encode("ascii")).hexdigest()


def _append(execute, stream: str, entry: Event) -> int:
    previous = execute(
        "UPDATE audit_chain_head SET sequence=sequence WHERE id='ledger' RETURNING sequence,digest",
        {},
    ).fetchone()
    if previous is None:
        raise PublicError(503, "Audit recording is unavailable.")
    sequence, predecessor = previous[0] + 1, previous[1]
    payload = entry.model_dump()
    payload["persisted"] = utc_now()
    digest = event_digest(stream, sequence, predecessor, payload)
    execute(
        "INSERT INTO audit_chain_entries "
        "(sequence,event_id,event_type,recorded,esr_ref,organization_ref,"
        "payload,predecessor,digest) "
        "VALUES (:sequence,:event_id,:event_type,:recorded,:esr_ref,:organization_ref,"
        ":payload,:predecessor,:digest)",
        dict(
            sequence=sequence,
            event_id=entry.event_id,
            event_type=entry.event_type,
            recorded=payload["persisted"],
            esr_ref=entry.esr_ref,
            organization_ref=entry.organization_ref,
            payload=canonical(payload),
            predecessor=predecessor,
            digest=digest,
        ),
    )
    execute(
        "UPDATE audit_chain_head SET sequence=:sequence,digest=:digest WHERE id='ledger'",
        {"sequence": sequence, "digest": digest},
    )
    return sequence


def _monitor(execute, stream: str, entry: Event) -> None:
    from datetime import UTC, datetime, timedelta

    rules = {
        "authentication.denied": (10, "repeated_authentication_denials"),
        "authorization.denied": (10, "repeated_authorization_denials"),
        "ai.denied": (10, "repeated_model_policy_denials"),
    }
    if entry.event_type not in rules:
        return
    threshold, rule = rules[entry.event_type]
    cutoff = (datetime.now(UTC) - timedelta(minutes=5)).isoformat(timespec="microseconds")
    if (
        len(
            execute(
                "SELECT sequence FROM audit_chain_entries "
                "WHERE event_type=:event AND recorded>=:cutoff "
                "LIMIT :threshold",
                {"event": entry.event_type, "cutoff": cutoff, "threshold": threshold},
            ).fetchall()
        )
        < threshold
    ):
        return
    recent = execute(
        "SELECT payload FROM audit_chain_entries "
        "WHERE event_type='audit.alert' AND recorded>=:cutoff",
        {"cutoff": cutoff},
    )
    if not any(json.loads(row[0])["operation"] == rule for row in recent):
        _append(execute, stream, new_event("audit.alert", rule, count=threshold))


def append_workspace(db, entry: Event) -> int | None:
    from app.core.config import settings

    if db.get_bind().dialect.name == "sqlite":
        marker = db.execute(text("PRAGMA application_id")).scalar_one()
        if marker != LEDGER_MARKER:
            if settings.app_env == "dev" and marker == 0:
                return None  # Explicit migration is required to commission a legacy store.
            raise PublicError(503, "Audit recording is unavailable.")

    def execute(sql, values):
        return db.execute(text(sql), values)

    sequence = _append(execute, "workspace", entry)
    _monitor(execute, "workspace", entry)
    return sequence


def append_account(db: sqlite3.Connection, entry: Event) -> int | None:
    marker = db.execute("PRAGMA application_id").fetchone()[0]
    if marker == 0:
        return None  # Schema version 2 remains compatible before explicit audit commissioning.
    if marker != LEDGER_MARKER:
        raise PublicError(503, "Audit recording is unavailable.")
    sequence = _append(db.execute, "account", entry)
    _monitor(db.execute, "account", entry)
    return sequence


def observe(event_type: str, operation: str, **fields) -> None:
    """Durable separate observation. Failure cannot change the original authorization decision."""
    from app.core.database import SessionLocal

    try:
        entry = new_event(event_type, operation, **fields)
        if REGISTRY[entry.event_type].mandatory:
            raise ValueError("Mandatory events need an owning transaction.")
        with SessionLocal() as db:
            sqlite = db.get_bind().dialect.name == "sqlite"
            if sqlite:
                prior = db.execute(text("PRAGMA busy_timeout")).scalar_one()
                db.execute(text("PRAGMA busy_timeout=200"))
            try:
                append_workspace(db, entry)
                db.flush()
            finally:
                if sqlite:
                    db.execute(text(f"PRAGMA busy_timeout={int(prior)}"))
            db.commit()
    except Exception:
        logger.error("audit_observation_unavailable")
