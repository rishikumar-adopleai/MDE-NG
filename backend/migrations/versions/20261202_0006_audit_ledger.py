"""Add the authoritative workspace audit stream."""

from alembic import op
from sqlalchemy import inspect, text

revision = "20261202_0006"
down_revision = "20261202_0005"
branch_labels = None
depends_on = None


def upgrade():
    from app.security.audit.storage import LEDGER_MARKER, LEDGER_TABLES

    bind = op.get_bind()
    inspector = inspect(bind)
    exists = [inspector.has_table(table.name) for table in LEDGER_TABLES]
    if not any(exists):
        for table in LEDGER_TABLES:
            table.create(bind)
        return
    if not all(exists):
        raise RuntimeError("Audit ledger schema is incomplete.")
    for table in LEDGER_TABLES:
        actual = {column["name"] for column in inspector.get_columns(table.name)}
        primary = inspector.get_pk_constraint(table.name)["constrained_columns"]
        if actual != set(table.c.keys()) or primary != [col.name for col in table.primary_key]:
            raise RuntimeError("Audit ledger schema does not match the expected structure.")
    if bind.dialect.name == "sqlite":
        marker = bind.exec_driver_sql("PRAGMA application_id").scalar_one()
        names = set(
            bind.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='trigger' AND tbl_name='audit_chain_entries'"
                )
            ).scalars()
        )
        required = {"audit_no_update", "audit_no_delete", "audit_no_replace"}
        if marker != LEDGER_MARKER or not required.issubset(names):
            raise RuntimeError("Audit ledger protections are missing.")


def downgrade():
    from app.security.audit.storage import entries, head

    bind = op.get_bind()
    if bind.execute(text("SELECT 1 FROM audit_chain_entries LIMIT 1")).first():
        raise RuntimeError("Preserve audit history before changing the workspace schema.")
    entries.drop(bind)
    head.drop(bind)
    if bind.dialect.name == "sqlite":
        bind.exec_driver_sql("PRAGMA application_id=0")
    elif bind.dialect.name == "postgresql":
        bind.exec_driver_sql("DROP FUNCTION mde_audit_reject_write()")
