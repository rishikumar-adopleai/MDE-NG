"""Add Layer 3 organization, case, VA and verified identity scope tables."""

from alembic import op

from app.models import (
    CaseAccessGrant,
    CaseOrganization,
    ClaimantIdentityBinding,
    ExaminerIdentityBinding,
    Organization,
    StaffOrganizationMembership,
    VAOrganizationScope,
)

revision = "20261130_0003"
down_revision = "20261123_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    for model in (
        Organization, StaffOrganizationMembership, CaseOrganization, CaseAccessGrant,
        VAOrganizationScope, ClaimantIdentityBinding, ExaminerIdentityBinding,
    ):
        model.__table__.create(bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    for model in (
        ExaminerIdentityBinding, ClaimantIdentityBinding, VAOrganizationScope,
        CaseAccessGrant, CaseOrganization, StaffOrganizationMembership, Organization,
    ):
        model.__table__.drop(bind, checkfirst=True)
