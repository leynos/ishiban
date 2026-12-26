"""SQLAlchemy schema metadata for the durable observation journal.

JournalWriter and SourceJournal share the event and receipt tables. Their
provider keys match migration 0005_source_replay and preserve one workspace
cursor across independent streams.
"""

import sqlalchemy as sa

from ishiban.session_registry import LEGACY_PROVIDER

metadata = sa.MetaData()

source_events = sa.Table(
    "source_events",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("workspace_id", sa.String(255), nullable=False),
    sa.Column("stream_id", sa.String(255)),
    sa.Column("sequence", sa.Integer),
    sa.Column("source", sa.String(32), nullable=False),
    sa.Column("event_type", sa.String(64), nullable=False),
    sa.Column("session_id", sa.String(255)),
    sa.Column("observed_at", sa.BigInteger),
    sa.Column("received_at", sa.String(40), nullable=False),
    sa.Column("payload_json", sa.Text, nullable=False),
    sa.Column("projection_json", sa.Text),
    sa.Column(
        "provider_instance", sa.String, nullable=False, server_default=LEGACY_PROVIDER
    ),
    sa.UniqueConstraint(
        "workspace_id",
        "provider_instance",
        "stream_id",
        "sequence",
        name="uq_source_stream_sequence",
    ),
    sqlite_autoincrement=True,
)

sessions = sa.Table(
    "sessions",
    metadata,
    sa.Column("workspace_id", sa.String(255), primary_key=True),
    sa.Column("session_id", sa.String(255), primary_key=True),
    sa.Column("machine_id", sa.String(255), nullable=False),
    sa.Column("projection_json", sa.Text, nullable=False),
)

turns = sa.Table(
    "turns",
    metadata,
    sa.Column("workspace_id", sa.String(255), primary_key=True),
    sa.Column("session_id", sa.String(255), primary_key=True),
    sa.Column("user_turn_id", sa.String(255), primary_key=True),
    sa.Column("assistant_turn_id", sa.String(255)),
    sa.Column("state", sa.String(64), nullable=False),
    sa.Column("duration_ms", sa.Integer),
    sa.Column("last_event_id", sa.Integer, nullable=False),
    sa.Column("projection_json", sa.Text, nullable=False),
    sa.ForeignKeyConstraint(
        ["workspace_id", "session_id"],
        ["sessions.workspace_id", "sessions.session_id"],
        ondelete="CASCADE",
        name="fk_turns_session",
    ),
)

collector_state = sa.Table(
    "collector_state",
    metadata,
    sa.Column("workspace_id", sa.String(255), primary_key=True),
    sa.Column("generation", sa.Integer, nullable=False),
    sa.Column("state", sa.String(32), nullable=False),
    sa.Column("last_error", sa.String(500)),
    sa.Column("last_received_at", sa.String(40)),
    sa.Column("last_event_id", sa.Integer, nullable=False),
)

repository_default_branches = sa.Table(
    "repository_default_branches",
    metadata,
    sa.Column("repository", sa.String(255), primary_key=True),
    sa.Column("branch_name", sa.String(255), nullable=False),
    sa.Column("observed_at", sa.Float, nullable=False),
    sa.Column("last_used_at", sa.Float, nullable=False),
)

# A reconnect snapshot that changes nothing appends no journal row, so its
# ``(stream_id, sequence)`` identity would otherwise be forgotten. A later
# retry of that same decoded event (after an uncertain acknowledgement) would
# re-evaluate it against a newer projection, decide it changes something, and
# restore stale fields. This receipt keeps the skip decision so a retry returns
# the original cursor without re-evaluating or appending a row.
skipped_stream_events = sa.Table(
    "skipped_stream_events",
    metadata,
    sa.Column("workspace_id", sa.String(255), primary_key=True),
    sa.Column(
        "provider_instance", sa.String, primary_key=True, server_default=LEGACY_PROVIDER
    ),
    sa.Column("stream_id", sa.String(255), primary_key=True),
    sa.Column("sequence", sa.Integer, primary_key=True),
    sa.Column("cursor", sa.Integer, nullable=False),
)

# A parent can be referenced before it has a projection.
session_bindings = sa.Table(
    "session_bindings",
    metadata,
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

source_generations = sa.Table(
    "source_generations",
    metadata,
    sa.Column("workspace_id", sa.String, primary_key=True),
    sa.Column("provider_instance", sa.String, primary_key=True),
    sa.Column("upstream_workspace", sa.String, nullable=False),
    sa.Column("generation", sa.Integer, nullable=False),
    sa.Column("state", sa.String(32), nullable=False, server_default="stopped"),
    sa.Column("last_error", sa.String(500)),
    sa.Column("last_received_at", sa.String(40)),
    sa.Column("last_event_id", sa.Integer, nullable=False, server_default="0"),
)

# Derived evidence for the quiet-session queue; see ishiban.storage.settled_sessions.
settled_sessions = sa.Table(
    "settled_sessions",
    metadata,
    sa.Column("workspace_id", sa.String, primary_key=True),
    sa.Column("session_id", sa.String, primary_key=True),
    sa.Column("activity_key", sa.Text, nullable=False),
)

# The last finished turn that had its one early check, for the same queue.
checked_turns = sa.Table(
    "checked_turns",
    metadata,
    sa.Column("workspace_id", sa.String, primary_key=True),
    sa.Column("session_id", sa.String, primary_key=True),
    sa.Column("turn", sa.Text, nullable=False),
)
