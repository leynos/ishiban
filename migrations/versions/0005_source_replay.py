"""Namespace replay identity without changing any published journal cursor.

After 0004_session_bindings, rebuild source_events and skipped_stream_events
with provider-scoped replay keys. Preserve existing IDs, receipt cursors and
the SQLite autoincrement high-water mark so published IDs cannot be reused.
"""

import sqlalchemy as sa
from alembic import context, op

revision: str = "0005_source_replay"
down_revision: str | None = "0004_session_bindings"
branch_labels: str | None = None
depends_on: str | None = None


def _rebuild_events(*, scoped: bool) -> None:
    """Replace the SQLite unique constraint while preserving AUTOINCREMENT.

    For example, a removed tail row must never make its cursor reusable.
    """
    op.execute("""
        CREATE TEMP TABLE saved_position AS
        SELECT seq FROM sqlite_sequence WHERE name = 'source_events'
    """)
    with op.batch_alter_table(
        "source_events", recreate="always", table_kwargs={"sqlite_autoincrement": True}
    ) as batch:
        batch.drop_constraint("uq_source_stream_sequence", type_="unique")
        columns = ["workspace_id", "stream_id", "sequence"]
        if scoped:
            batch.add_column(
                sa.Column(
                    "provider_instance",
                    sa.String,
                    nullable=False,
                    server_default="lody-default",
                )
            )
            columns.insert(1, "provider_instance")
        else:
            batch.drop_column("provider_instance")
        batch.create_unique_constraint("uq_source_stream_sequence", columns)
    op.execute("""
        UPDATE sqlite_sequence
        SET seq = max(seq, (SELECT seq FROM saved_position))
        WHERE name = 'source_events' AND EXISTS (SELECT 1 FROM saved_position)
    """)
    op.execute("""
        INSERT INTO sqlite_sequence(name, seq)
        SELECT 'source_events', seq FROM saved_position
        WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = 'source_events')
    """)
    op.execute("DROP TABLE temp.saved_position")


def _rebuild_receipts(*, scoped: bool) -> None:
    """Keep skipped-snapshot receipts scoped like committed rows."""
    op.rename_table("skipped_stream_events", "previous_receipts")
    columns = [
        sa.Column("workspace_id", sa.String(255), primary_key=True),
        sa.Column("stream_id", sa.String(255), primary_key=True),
        sa.Column("sequence", sa.Integer, primary_key=True),
        sa.Column("cursor", sa.Integer, nullable=False),
    ]
    if scoped:
        columns.insert(
            1,
            sa.Column(
                "provider_instance",
                sa.String,
                primary_key=True,
                server_default="lody-default",
            ),
        )
    op.create_table("skipped_stream_events", *columns)
    op.execute("""
        INSERT INTO skipped_stream_events (workspace_id, stream_id, sequence, cursor)
        SELECT workspace_id, stream_id, sequence, cursor FROM previous_receipts
    """)
    op.drop_table("previous_receipts")


def upgrade() -> None:
    """Keep the original instance's generation in the existing collector row."""
    _rebuild_events(scoped=True)
    _rebuild_receipts(scoped=True)
    op.create_table(
        "source_generations",
        sa.Column("workspace_id", sa.String, primary_key=True),
        sa.Column("provider_instance", sa.String, primary_key=True),
        sa.Column("upstream_workspace", sa.String, nullable=False),
        sa.Column("generation", sa.Integer, nullable=False),
    )


def downgrade() -> None:
    """Reject rollback when the old schema cannot preserve source ownership.

    Raises
    ------
    RuntimeError
        If provider state would be lost or cannot be checked.
    """
    if context.is_offline_mode():
        message = "Checking replay ownership requires an online downgrade."
        raise RuntimeError(message)
    foreign = op.get_bind().scalar(
        sa.text("""
        SELECT EXISTS(SELECT 1 FROM source_generations)
            OR EXISTS(SELECT 1 FROM source_events
                      WHERE provider_instance != 'lody-default')
            OR EXISTS(SELECT 1 FROM skipped_stream_events
                      WHERE provider_instance != 'lody-default')
    """)
    )
    if foreign:
        message = "Downgrade would lose source replay ownership."
        raise RuntimeError(message)
    _rebuild_events(scoped=False)
    _rebuild_receipts(scoped=False)
    op.drop_table("source_generations")
