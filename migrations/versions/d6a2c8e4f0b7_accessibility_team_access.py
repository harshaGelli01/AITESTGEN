"""accessibility applications: team workspaces and per-application access

Gives `accessibility_application` Functional Testing's access model
(e3b8c1d7a4f6): `team_id` (NULL = the adder's personal workspace),
`created_by_id` / `created_by_name`, and its own
`accessibility_application_member` grants table.

`created_by` is renamed to `created_by_id` and becomes nullable with ON DELETE
SET NULL, like `application.created_by_id` — the old NOT NULL / no-action FK
made removing anyone who had added an accessibility application fail.

Backfill, the same rule Functional Testing used when teams arrived (every
statement is safe to repeat): existing applications move into their
organisation's Default team; the adder becomes their locked `app_admin`; every
other standard user gets `contributor`, so nobody loses the access the
organisation-wide list gave them.

Revision ID: d6a2c8e4f0b7
Revises: b4f8c2d6e1a9
"""

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "d6a2c8e4f0b7"
down_revision: str = "b4f8c2d6e1a9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "accessibility_application", "created_by", new_column_name="created_by_id", nullable=True
    )
    op.drop_constraint(
        "accessibility_application_created_by_fkey", "accessibility_application", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_accessibility_application_created_by_id",
        "accessibility_application",
        "platform_user",
        ["created_by_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column(
        "accessibility_application",
        sa.Column("created_by_name", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    )
    op.add_column("accessibility_application", sa.Column("team_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_accessibility_application_team_id",
        "accessibility_application",
        "team",
        ["team_id"],
        ["id"],
    )
    op.create_index(
        op.f("ix_accessibility_application_team_id"),
        "accessibility_application",
        ["team_id"],
        unique=False,
    )

    op.create_table(
        "accessibility_application_member",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("role", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("granted_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["application_id"], ["accessibility_application.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["platform_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["granted_by_id"], ["platform_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "application_id", "user_id", name="uq_accessibility_application_member_app_user"
        ),
    )
    op.create_index(
        op.f("ix_accessibility_application_member_application_id"),
        "accessibility_application_member",
        ["application_id"],
    )
    op.create_index(
        op.f("ix_accessibility_application_member_user_id"),
        "accessibility_application_member",
        ["user_id"],
    )

    op.execute(
        """
        UPDATE accessibility_application a SET created_by_name = u.name
        FROM platform_user u WHERE u.id = a.created_by_id AND a.created_by_name IS NULL
        """
    )
    op.execute(
        """
        UPDATE accessibility_application a SET team_id = t.id
        FROM team t WHERE t.organization_id = a.organization_id AND t.is_default AND a.team_id IS NULL
        """
    )
    op.execute(
        """
        INSERT INTO accessibility_application_member (application_id, user_id, role, granted_by_id, created_at)
        SELECT a.id, a.created_by_id, 'app_admin', a.created_by_id, now()
        FROM accessibility_application a WHERE a.created_by_id IS NOT NULL
        ON CONFLICT (application_id, user_id) DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO accessibility_application_member (application_id, user_id, role, created_at)
        SELECT a.id, u.id, 'contributor', now()
        FROM accessibility_application a JOIN platform_user u ON u.organization_id = a.organization_id
        WHERE u.role = 'standard_user'
        ON CONFLICT (application_id, user_id) DO NOTHING
        """
    )


def downgrade() -> None:
    op.drop_table("accessibility_application_member")
    op.drop_index(
        op.f("ix_accessibility_application_team_id"), table_name="accessibility_application"
    )
    op.drop_constraint(
        "fk_accessibility_application_team_id", "accessibility_application", type_="foreignkey"
    )
    op.drop_column("accessibility_application", "team_id")
    op.drop_column("accessibility_application", "created_by_name")
    op.drop_constraint(
        "fk_accessibility_application_created_by_id",
        "accessibility_application",
        type_="foreignkey",
    )
    # Fails (rather than deleting anything) if an adder has since been removed:
    # those rows have no one to give back to NOT NULL.
    op.alter_column(
        "accessibility_application", "created_by_id", new_column_name="created_by", nullable=False
    )
    op.create_foreign_key(
        "accessibility_application_created_by_fkey",
        "accessibility_application",
        "platform_user",
        ["created_by"],
        ["id"],
    )
