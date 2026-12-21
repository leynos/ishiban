"""Retain per-instance lifecycle state alongside the source generation.

Add state, last_error, last_received_at and last_event_id to source_generations.
The ishiban.storage.source_health reader joins the phase and receipt time to
the workspace snapshot without advancing the journal cursor.
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0006_source_health"
down_revision: str | None = "0005_source_replay"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Treat existing replay positions as stopped until a worker starts."""
    op.add_column(
        "source_generations",
        sa.Column("state", sa.String(32), nullable=False, server_default="stopped"),
    )
    op.add_column("source_generations", sa.Column("last_error", sa.String(500)))
    op.add_column("source_generations", sa.Column("last_received_at", sa.String(40)))
    op.add_column(
        "source_generations",
        sa.Column("last_event_id", sa.Integer, nullable=False, server_default="0"),
    )


def downgrade() -> None:
    """Keep generation fences and journal evidence while dropping live status."""
    for column in ("last_event_id", "last_received_at", "last_error", "state"):
        op.drop_column("source_generations", column)
