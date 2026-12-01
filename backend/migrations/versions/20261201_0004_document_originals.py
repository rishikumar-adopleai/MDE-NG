"""Add the immutable evidence original and inspection store."""

import sqlalchemy as sa
from alembic import op

revision = "20261201_0004"
down_revision = "20261130_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "security_document_originals" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "security_document_originals",
        sa.Column("document_id", sa.String(80), primary_key=True),
        sa.Column("esr_id", sa.String(80), nullable=False),
        sa.Column("organization_id", sa.String(80), nullable=False),
        sa.Column("uploaded_by", sa.String(100), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("inspected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("display_filename", sa.String(150), nullable=False),
        sa.Column("file_format", sa.String(10), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("scan_status", sa.String(24), nullable=False),
        sa.Column("scanner_engine", sa.String(80), nullable=False),
        sa.Column("scanner_signatures", sa.String(80), nullable=False),
        sa.Column("policy_version", sa.String(24), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
    )
    op.create_index("ix_security_document_originals_esr_id", "security_document_originals", ["esr_id"])


def downgrade() -> None:
    op.drop_table("security_document_originals")
