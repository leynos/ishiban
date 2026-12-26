"""Add the activity that each settled ``unknown`` answer was given for.

ishiban.storage.settled_sessions writes this table and quiet_rows reads it.
The rows are derived runtime evidence and never enter the journal.
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0007_settled_sessions"
down_revision: str | None = "0006_source_health"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Start empty, so each unknown session is read at most once more."""
    op.create_table(
        "settled_sessions",
        sa.Column("workspace_id", sa.String, primary_key=True),
        sa.Column("session_id", sa.String, primary_key=True),
        sa.Column("activity_key", sa.Text, nullable=False),
    )


def downgrade() -> None:
    """Forget the answers; the queue can ask Lody again."""
    op.drop_table("settled_sessions")
