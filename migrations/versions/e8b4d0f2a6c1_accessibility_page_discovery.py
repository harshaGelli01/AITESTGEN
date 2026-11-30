"""accessibility page discovery: runs, pages, discovery_required

Release 1 of the Accessibility module's page discovery:
`accessibility_page_discovery` (one row per run; a partial unique index lets
only one run per application be `running`, so two concurrent starts can't
both win), `accessibility_page` (one row per page, unique per application
and URL) and `accessibility_application.discovery_required`. Existing
applications get False, so nothing starts for them by surprise; new ones
default to True in the API.

Revision ID: e8b4d0f2a6c1
Revises: d6a2c8e4f0b7
"""

import sqlalchemy as sa
import sqlmodel
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e8b4d0f2a6c1"
down_revision: str = "d6a2c8e4f0b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "accessibility_application",
        sa.Column(
            "discovery_required", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )

    op.create_table(
        "accessibility_page_discovery",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("external_id", sa.UUID(), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("started_by", sa.UUID(), nullable=True),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("stage", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("pages_visited", sa.Integer(), nullable=False),
        sa.Column("pages_failed", sa.Integer(), nullable=False),
        sa.Column("pages_need_browser", sa.Integer(), nullable=False),
        sa.Column("pages_need_sign_in", sa.Integer(), nullable=False),
        sa.Column("not_visited", sa.Integer(), nullable=False),
        sa.Column("limitations", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("failure_reason", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["organization_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(["application_id"], ["accessibility_application.id"]),
        sa.ForeignKeyConstraint(["started_by"], ["platform_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_accessibility_page_discovery_external_id"),
        "accessibility_page_discovery",
        ["external_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_accessibility_page_discovery_organization_id"),
        "accessibility_page_discovery",
        ["organization_id"],
    )
    op.create_index(
        op.f("ix_accessibility_page_discovery_application_id"),
        "accessibility_page_discovery",
        ["application_id"],
    )
    op.create_index(
        "ux_accessibility_page_discovery_one_running",
        "accessibility_page_discovery",
        ["application_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )

    op.create_table(
        "accessibility_page",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("external_id", sa.UUID(), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("url", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("url_pattern", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("title", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("sources", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("discovery_method", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("strategy_decision", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("strategy_reason_code", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("strategy_reason", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("visit_status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("fetch_error", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("included", sa.Boolean(), nullable=False),
        sa.Column("first_found_run_id", sa.UUID(), nullable=True),
        sa.Column("last_seen_run_id", sa.UUID(), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(["application_id"], ["accessibility_application.id"]),
        sa.ForeignKeyConstraint(["first_found_run_id"], ["accessibility_page_discovery.id"]),
        sa.ForeignKeyConstraint(["last_seen_run_id"], ["accessibility_page_discovery.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("application_id", "url", name="uq_accessibility_page_app_url"),
    )
    op.create_index(
        op.f("ix_accessibility_page_external_id"),
        "accessibility_page",
        ["external_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_accessibility_page_organization_id"), "accessibility_page", ["organization_id"]
    )
    op.create_index(
        "ix_accessibility_page_app_pattern", "accessibility_page", ["application_id", "url_pattern"]
    )


def downgrade() -> None:
    op.drop_table("accessibility_page")
    op.drop_table("accessibility_page_discovery")
    op.drop_column("accessibility_application", "discovery_required")
