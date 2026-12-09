"""Typed records for the exported status feed and its retained source fields.

The source records declare only the fields the feed may read. ``msgspec``
ignores every undeclared key, so a field added to the private projection later
cannot reach an exported file without a deliberate change here.
"""

import msgspec as ms

FEED_VERSION = 1


class FeedPullRequest(ms.Struct, rename="camel"):
    """Identify one associated pull request by its public GitHub facts."""

    url: str
    status: str
    title: str | None = None


class FeedBlocker(ms.Struct, rename="camel"):
    """Explain why a session needs attention, without transcript content."""

    kind: str
    summary: str


class FeedSession(ms.Struct, rename="camel"):
    """Describe one task with only the fields approved for publication."""

    session_id: str
    title: str
    link: str | None
    repo_full_name: str | None
    branch_name: str | None
    parent_session_id: str | None
    state: str
    freshness: str
    stage: str
    stage_reason: str
    pull_requests: list[FeedPullRequest]
    last_progress_at: str | None
    blocker: FeedBlocker | None


class FeedCollector(ms.Struct, rename="camel"):
    """Repeat the collector health recorded with the snapshot."""

    state: str
    generation: int
    last_error: str | None
    last_received_at: str | None


class FeedEvidence(ms.Struct, rename="camel"):
    """Judge whether the exported facts still reflect a reporting collector."""

    status: str
    reason: str
    last_observation_at: str | None
    last_journal_write_at: str | None
    stale_after_seconds: int


class FeedCounts(ms.Struct, rename="camel"):
    """Account for every retained session, exported or deliberately omitted."""

    exported: int
    archived_omitted: int
    removed_omitted: int


class StatusFeed(ms.Struct, rename="camel"):
    """One complete exported snapshot of a workspace's task status."""

    version: int
    exported_at: str
    workspace_id: str
    workspace_slug: str
    cursor: int
    collector: FeedCollector
    evidence: FeedEvidence
    counts: FeedCounts
    sessions: list[FeedSession]


class SourceTurn(ms.Struct, rename="camel"):
    """Read only a retained turn's outcome and its optional failure text."""

    state: str = ""
    error: str | None = None


class SourceSession(ms.Struct, rename="camel"):
    """Read the allowlisted fields of one retained session projection."""

    session_id: str
    title: str = ""
    archived: bool = False
    removed: bool = False
    state: str = "unknown"
    freshness: str = "unavailable"
    repo_full_name: str | None = None
    branch_name: str | None = None
    parent_session_id: str | None = None
    stage: str = "unclassified"
    stage_reason: str = ""
    pull_requests: list[FeedPullRequest] = ms.field(default_factory=list)
    latest_turn: SourceTurn | None = None
    last_observed_at: int | None = None


class SourceSnapshot(ms.Struct, rename="camel"):
    """Read the workspace snapshot fields that the feed republishes."""

    workspace_id: str
    cursor: int
    collector: FeedCollector
    sessions: list[SourceSession]
