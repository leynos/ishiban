"""Add the shared repository default-branch cache."""

import sqlalchemy as sa
from alembic import op

revision: str = "0002_repository_default_branches"
down_revision: str | None = "0001_initial_journal"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the shared cache used by the collector and inspector."""
    op.create_table(
        "repository_default_branches",
        sa.Column("repository", sa.String(255), primary_key=True),
        sa.Column("branch_name", sa.String(255), nullable=False),
        sa.Column("observed_at", sa.Float(), nullable=False),
        sa.Column("last_used_at", sa.Float(), nullable=False),
    )
    op.create_index(
        "ix_repository_default_branches_observed_at",
        "repository_default_branches",
        ["observed_at"],
    )


def downgrade() -> None:
    """Remove the shared default-branch cache."""
    op.drop_index(
        "ix_repository_default_branches_observed_at",
        table_name="repository_default_branches",
    )
    op.drop_table("repository_default_branches")
