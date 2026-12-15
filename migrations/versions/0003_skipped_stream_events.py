"""Add the skipped-snapshot replay receipts."""

import sqlalchemy as sa
from alembic import op

revision: str = "0003_skipped_stream_events"
down_revision: str | None = "0002_repository_default_branches"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the receipt that keeps a skipped snapshot's replay identity."""
    op.create_table(
        "skipped_stream_events",
        sa.Column("workspace_id", sa.String(255), primary_key=True),
        sa.Column("stream_id", sa.String(255), primary_key=True),
        sa.Column("sequence", sa.Integer, primary_key=True),
        sa.Column("cursor", sa.Integer, nullable=False),
    )


def downgrade() -> None:
    """Remove the skipped-snapshot replay receipts."""
    op.drop_table("skipped_stream_events")
