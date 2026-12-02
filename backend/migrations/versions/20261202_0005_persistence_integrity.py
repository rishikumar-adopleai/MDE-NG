"""Enforce relational organization scope and preserve original evidence bytes."""

import sqlalchemy as sa
from alembic import op

revision = "20261202_0005"
down_revision = "20261201_0004"
branch_labels = None
depends_on = None

ORIGINALS = "security_document_originals"
CASES = "security_case_organizations"
ORGANIZATIONS = "security_organizations"
GRANTS = "security_case_grants"
MEMBERSHIPS = "security_staff_organizations"
VA_SCOPES = "security_va_organization_scopes"
OWNED_TABLES = (CASES, MEMBERSHIPS, VA_SCOPES)
COMPOSITE_TABLES = (ORIGINALS, GRANTS)
ACTIVE_KEYS = {
    GRANTS: ("account_id", "esr_id"),
    MEMBERSHIPS: ("account_id", "organization_id"),
    VA_SCOPES: ("account_id", "organization_id"),
}
IMMUTABLE = (
    "document_id",
    "esr_id",
    "organization_id",
    "uploaded_by",
    "uploaded_at",
    "display_filename",
    "file_format",
    "size",
    "sha256",
    "content",
)


def preflight(bind):
    inspector = sa.inspect(bind)
    original_columns = {column["name"] for column in inspector.get_columns(ORIGINALS)}
    if not set(
        IMMUTABLE
        + (
            "inspected_at",
            "scan_status",
            "scanner_engine",
            "scanner_signatures",
            "policy_version",
        )
    ).issubset(original_columns) or inspector.get_pk_constraint(ORIGINALS).get(
        "constrained_columns"
    ) != ["document_id"]:
        raise RuntimeError(
            "Unsupported document original schema. Correct the schema before migrating."
        )
    for table in OWNED_TABLES:
        count = bind.scalar(
            sa.text(
                f"SELECT count(*) FROM {table} t WHERE NOT EXISTS "
                f"(SELECT 1 FROM {ORGANIZATIONS} o WHERE o.organization_id=t.organization_id)"
            )
        )
        if count:
            raise RuntimeError(
                f"Migration blocked by invalid organization relationships in {table}."
            )
    for table in COMPOSITE_TABLES:
        count = bind.scalar(
            sa.text(
                f"SELECT count(*) FROM {table} t WHERE NOT EXISTS "
                f"(SELECT 1 FROM {CASES} c WHERE c.esr_id=t.esr_id "
                "AND c.organization_id=t.organization_id)"
            )
        )
        if count:
            raise RuntimeError(f"Migration blocked by case ownership mismatches in {table}.")
    for table, columns in ACTIVE_KEYS.items():
        count = bind.scalar(
            sa.text(
                f"SELECT count(*) FROM (SELECT 1 FROM {table} WHERE active=1 "
                f"GROUP BY {', '.join(columns)} HAVING count(*) > 1) duplicates"
            )
        )
        if count:
            raise RuntimeError(f"Migration blocked by duplicate active assignments in {table}.")


def sqlite_guard(name, table, event, condition):
    op.execute(
        f"CREATE TRIGGER mde8b_{name} BEFORE {event} ON {table} "
        f"WHEN {condition} BEGIN SELECT RAISE(ABORT, 'Workspace integrity constraint'); END"
    )


def sqlite_constraints():
    for table in OWNED_TABLES:
        condition = (
            f"NOT EXISTS (SELECT 1 FROM {ORGANIZATIONS} WHERE organization_id=NEW.organization_id)"
        )
        sqlite_guard(f"{table}_insert", table, "INSERT", condition)
        sqlite_guard(f"{table}_update", table, "UPDATE OF organization_id", condition)
    for table in COMPOSITE_TABLES:
        condition = (
            f"NOT EXISTS (SELECT 1 FROM {CASES} WHERE esr_id=NEW.esr_id "
            "AND organization_id=NEW.organization_id)"
        )
        sqlite_guard(f"{table}_insert", table, "INSERT", condition)
        sqlite_guard(f"{table}_update", table, "UPDATE OF esr_id, organization_id", condition)
    dependents = " OR ".join(
        f"EXISTS (SELECT 1 FROM {table} WHERE esr_id=OLD.esr_id "
        "AND organization_id=OLD.organization_id)"
        for table in COMPOSITE_TABLES
    )
    sqlite_guard("case_parent_delete", CASES, "DELETE", dependents)
    sqlite_guard(
        "case_parent_replace", CASES, "INSERT",
        f"EXISTS (SELECT 1 FROM {CASES} WHERE esr_id=NEW.esr_id "
        "AND organization_id IS NOT NEW.organization_id)",
    )
    sqlite_guard(
        "case_parent_update",
        CASES,
        "UPDATE OF esr_id, organization_id",
        f"(OLD.esr_id IS NOT NEW.esr_id OR OLD.organization_id IS NOT NEW.organization_id) "
        f"AND ({dependents})",
    )
    dependents = " OR ".join(
        f"EXISTS (SELECT 1 FROM {table} WHERE organization_id=OLD.organization_id)"
        for table in OWNED_TABLES
    )
    sqlite_guard("organization_delete", ORGANIZATIONS, "DELETE", dependents)
    sqlite_guard(
        "organization_update",
        ORGANIZATIONS,
        "UPDATE OF organization_id",
        f"OLD.organization_id IS NOT NEW.organization_id AND ({dependents})",
    )
    changed = " OR ".join(f"OLD.{column} IS NOT NEW.{column}" for column in IMMUTABLE)
    sqlite_guard("original_update", ORIGINALS, "UPDATE", changed)
    sqlite_guard("original_delete", ORIGINALS, "DELETE", "1")
    sqlite_guard(
        "original_replace", ORIGINALS, "INSERT",
        f"EXISTS (SELECT 1 FROM {ORIGINALS} WHERE document_id=NEW.document_id)",
    )


def postgres_constraints():
    op.create_unique_constraint("uq_mde8b_case_owner", CASES, ["esr_id", "organization_id"])
    for table in OWNED_TABLES:
        op.create_foreign_key(
            f"fk_mde8b_{table}", table, ORGANIZATIONS, ["organization_id"], ["organization_id"]
        )
    for table in COMPOSITE_TABLES:
        op.create_foreign_key(
            f"fk_mde8b_{table}",
            table,
            CASES,
            ["esr_id", "organization_id"],
            ["esr_id", "organization_id"],
        )
    old = ", ".join(f"OLD.{column}" for column in IMMUTABLE)
    new = ", ".join(f"NEW.{column}" for column in IMMUTABLE)
    op.execute(f"""
        CREATE FUNCTION mde8b_preserve_original() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'Original history is protected' USING ERRCODE = '23000';
            END IF;
            IF ROW({old}) IS DISTINCT FROM ROW({new}) THEN
                RAISE EXCEPTION 'Original history is protected' USING ERRCODE = '23000';
            END IF;
            RETURN NEW;
        END;
        $$;
    """)
    op.execute(f"""
        CREATE TRIGGER mde8b_preserve_original BEFORE UPDATE OR DELETE ON {ORIGINALS}
        FOR EACH ROW EXECUTE FUNCTION mde8b_preserve_original()
    """)


def upgrade():
    bind = op.get_bind()
    preflight(bind)
    for table, columns in ACTIVE_KEYS.items():
        op.create_index(
            f"ux_mde8b_{table}",
            table,
            list(columns),
            unique=True,
            sqlite_where=sa.text("active = 1"),
            postgresql_where=sa.text("active = 1"),
        )
    if bind.dialect.name == "postgresql":
        postgres_constraints()
    else:
        sqlite_constraints()


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"DROP TRIGGER mde8b_preserve_original ON {ORIGINALS}")
        op.execute("DROP FUNCTION mde8b_preserve_original()")
        for table in COMPOSITE_TABLES + OWNED_TABLES:
            op.drop_constraint(f"fk_mde8b_{table}", table, type_="foreignkey")
        op.drop_constraint("uq_mde8b_case_owner", CASES, type_="unique")
    else:
        for table in OWNED_TABLES + COMPOSITE_TABLES:
            for event in ("insert", "update"):
                op.execute(f"DROP TRIGGER mde8b_{table}_{event}")
        for prefix in ("case_parent", "organization", "original"):
            for event in ("delete", "update"):
                op.execute(f"DROP TRIGGER mde8b_{prefix}_{event}")
        op.execute("DROP TRIGGER mde8b_case_parent_replace")
        op.execute("DROP TRIGGER mde8b_original_replace")
    for table in ACTIVE_KEYS:
        op.drop_index(f"ux_mde8b_{table}", table_name=table)
