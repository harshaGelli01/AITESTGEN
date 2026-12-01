"""accessibility page discovery: browser fallback and sign-in outcome

Release 2: `accessibility_page.browser_status` / `browser_error` (a fixed
code, never a message) and `accessibility_page_discovery.pages_rendered` /
`sign_in_status`. All nullable or defaulted, so existing rows are unchanged.
No credential, cookie or browser-storage column.

Revision ID: f3a7c9e1b5d2
Revises: e8b4d0f2a6c1
"""

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "f3a7c9e1b5d2"
down_revision: str = "e8b4d0f2a6c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "accessibility_page",
        sa.Column("browser_status", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    )
    op.add_column(
        "accessibility_page",
        sa.Column("browser_error", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    )
    op.add_column(
        "accessibility_page_discovery",
        sa.Column("pages_rendered", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "accessibility_page_discovery",
        sa.Column("sign_in_status", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("accessibility_page_discovery", "sign_in_status")
    op.drop_column("accessibility_page_discovery", "pages_rendered")
    op.drop_column("accessibility_page", "browser_error")
    op.drop_column("accessibility_page", "browser_status")
