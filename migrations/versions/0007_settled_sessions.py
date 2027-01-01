"""Add what the quiet-session queue must remember across restarts.

``settled_sessions`` holds the activity that each final ``unknown`` answer was
given for, and ``checked_turns`` the last finished turn that had its check.
ishiban.storage.settled_sessions writes both and quiet_rows reads them.
The rows are derived runtime evidence and never enter the journal.
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0007_settled_sessions"
down_revision: str | None = "0006_source_health"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Start empty, so each session is read at most once more."""
    op.create_table(
        "settled_sessions",
        sa.Column("workspace_id", sa.String, primary_key=True),
        sa.Column("session_id", sa.String, primary_key=True),
        sa.Column("activity_key", sa.Text, nullable=False),
    )
    op.create_table(
        "checked_turns",
        sa.Column("workspace_id", sa.String, primary_key=True),
        sa.Column("session_id", sa.String, primary_key=True),
        sa.Column("turn", sa.Text, nullable=False),
    )


def downgrade() -> None:
    """Forget the answers; the queue can ask Lody again."""
    op.drop_table("checked_turns")
    op.drop_table("settled_sessions")
