"""Retain existing public IDs, including references to undiscovered parents.

Backfill the registry from both projected and historical session references.
An online downgrade checks that the old schema can recreate every binding
before dropping the table, preserving ownership across a rollback.
"""

import sqlalchemy as sa
from alembic import context, op

from ishiban import diagnostics

revision: str = "0004_session_bindings"
down_revision: str | None = "0003_skipped_stream_events"
branch_labels: str | None = None
depends_on: str | None = None

_LEGACY_BINDINGS = """
        SELECT workspace_id, id, 'lody-default', workspace_id, id FROM (
            SELECT workspace_id, session_id AS id FROM sessions
            UNION
            SELECT workspace_id, session_id FROM source_events
            WHERE session_id IS NOT NULL
            UNION
            SELECT workspace_id,
                CASE WHEN json_valid(projection_json) THEN
                    CASE WHEN json_type(projection_json, '$.parentSessionId') = 'text'
                    THEN json_extract(projection_json, '$.parentSessionId') END
                END
            FROM (
                SELECT workspace_id, projection_json FROM sessions
                UNION ALL
                SELECT workspace_id, projection_json FROM source_events
                WHERE session_id IS NOT NULL
            )
        ) WHERE id IS NOT NULL AND id != ''
"""


def upgrade() -> None:
    """Reserve the exact Lody identities without rewriting historic evidence."""
    op.create_table(
        "session_bindings",
        sa.Column("workspace_id", sa.String, primary_key=True),
        sa.Column("session_id", sa.String, primary_key=True),
        sa.Column("provider_instance", sa.String, nullable=False),
        sa.Column("upstream_workspace", sa.String, nullable=False),
        sa.Column("external_id", sa.String, nullable=False),
        sa.UniqueConstraint(
            "workspace_id",
            "provider_instance",
            "upstream_workspace",
            "external_id",
            name="uq_external_session",
        ),
    )
    op.execute(
        """
        INSERT INTO session_bindings
            (workspace_id, session_id, provider_instance,
             upstream_workspace, external_id)
        """
        + _LEGACY_BINDINGS
    )


def downgrade() -> None:
    """Allow rollback only if upgrading again can restore every binding.

    Raises
    ------
    RuntimeError
        If the prior schema cannot represent all owners, or verification
        cannot run because the migration is offline.
    """
    if context.is_offline_mode():
        message = "Checking session ownership requires an online downgrade."
        raise RuntimeError(message)
    columns = (
        "workspace_id",
        "session_id",
        "provider_instance",
        "upstream_workspace",
        "external_id",
    )
    current = sa.table("session_bindings", *(sa.column(name) for name in columns))
    unrecoverable = sa.select(current).except_(sa.text(_LEGACY_BINDINGS).columns())
    count = op.get_bind().scalar(
        sa.select(sa.func.count()).select_from(unrecoverable.subquery())
    )
    if count:
        message = (
            "Downgrade would lose session ownership. "
            f"operation=migration.0004.downgrade unrecoverable={count}"
        )
        diagnostics.get_logger(diagnostics.COLLECTOR).warning(message)
        raise RuntimeError(message)
    op.drop_table("session_bindings")
