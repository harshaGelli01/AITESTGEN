"""merge accessibility browser discovery and super admin team memberships heads

Revision ID: 05ced10784f2
Revises: d6f8a0b2c4e7, f3a7c9e1b5d2
Create Date: 2026-11-30 14:49:50.750906

"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '05ced10784f2'
down_revision: str | None = ('d6f8a0b2c4e7', 'f3a7c9e1b5d2')
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
