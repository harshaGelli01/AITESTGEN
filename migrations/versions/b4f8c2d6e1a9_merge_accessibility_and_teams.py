"""merge heads: accessibility applications + teams/workspace settings

Both branched from c4e8a1f6b2d9: the Accessibility module's table
(a7d3e9b1c5f2) and the teams / organisation limits / workspace settings chain
ending at c5e7a9b1d3f6. A merge revision (not a re-parent) keeps every
database state upgradable, including one that already applied either side.

Revision ID: b4f8c2d6e1a9
Revises: a7d3e9b1c5f2, c5e7a9b1d3f6
"""

revision: str = "b4f8c2d6e1a9"
down_revision: tuple[str, str] = ("a7d3e9b1c5f2", "c5e7a9b1d3f6")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
