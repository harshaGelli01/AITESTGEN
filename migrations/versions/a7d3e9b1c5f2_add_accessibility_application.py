"""Accessibility applications: the Accessibility module's own table, kept
separate from `application` so the two modules never share data.

Revision ID: a7d3e9b1c5f2
Revises: c4e8a1f6b2d9
"""

import sqlalchemy as sa
import sqlmodel
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a7d3e9b1c5f2"
down_revision: str | None = "c4e8a1f6b2d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "accessibility_application",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("external_id", sa.UUID(), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("url", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("login_url", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("environment", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("auth_method", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("secret_ref", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("standards", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["organization_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["platform_user.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_accessibility_application_external_id"),
        "accessibility_application",
        ["external_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_accessibility_application_organization_id"),
        "accessibility_application",
        ["organization_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_accessibility_application_organization_id"), table_name="accessibility_application"
    )
    op.drop_index(
        op.f("ix_accessibility_application_external_id"), table_name="accessibility_application"
    )
    op.drop_table("accessibility_application")
