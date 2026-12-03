"""Shape one retained workspace snapshot into the allowlisted status feed.

Everything here is pure: the caller supplies the snapshot, the last journal
write and the export time, so the same inputs always produce the same feed.
"""

import datetime as dt
import typing as typ

import msgspec

from ishiban.status_feed.evidence import DEFAULT_STALE_AFTER_SECONDS, assess_evidence
from ishiban.status_feed.links import resolve_root_id, session_link
from ishiban.status_feed.model import (
    FEED_VERSION,
    FeedBlocker,
    FeedCounts,
    FeedSession,
    SourceSession,
    SourceSnapshot,
    StatusFeed,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# Failure text is diagnostic, not a log: one bounded line is enough to triage.
BLOCKER_SUMMARY_LIMIT = 200
TITLE_LIMIT = 300
_WAITING_SUMMARY = "Lody reports the agent as waiting."
_FAILED_SUMMARY = "The latest turn failed."


class FeedOptions(msgspec.Struct, frozen=True, kw_only=True):
    """Fix the export time and policy for one feed build."""

    workspace_slug: str
    exported_at: dt.datetime
    stale_after_seconds: int = DEFAULT_STALE_AFTER_SECONDS
    include_archived: bool = False


def build_status_feed(
    snapshot: cabc.Mapping[str, object],
    last_journal_write_at: str | None,
    options: FeedOptions,
) -> StatusFeed:
    """Build the feed from a public snapshot, omitting unlisted fields.

    For example, a snapshot holding one archived and one live session exports
    the live session and counts one archived omission.

    Returns
    -------
    StatusFeed
        The complete document for ``latest.json`` and the optional page.

    A snapshot that does not match the retained projection contract fails with
    ``msgspec.ValidationError`` rather than exporting a partial document.
    """
    source = msgspec.convert(snapshot, SourceSnapshot)
    parents = {
        session.session_id: session.parent_session_id for session in source.sessions
    }
    is_exported = [
        options.include_archived or not (session.archived or session.removed)
        for session in source.sessions
    ]
    visible = [
        session
        for session, exported in zip(source.sessions, is_exported, strict=True)
        if exported
    ]
    omitted = [
        session
        for session, exported in zip(source.sessions, is_exported, strict=True)
        if not exported
    ]
    return StatusFeed(
        version=FEED_VERSION,
        exported_at=options.exported_at.isoformat(timespec="milliseconds"),
        workspace_id=source.workspace_id,
        workspace_slug=options.workspace_slug,
        cursor=source.cursor,
        collector=source.collector,
        evidence=assess_evidence(
            source.collector,
            last_journal_write_at,
            options.exported_at,
            options.stale_after_seconds,
        ),
        counts=FeedCounts(
            exported=len(visible),
            # A removed session is counted once, as removed, even if archived.
            archived_omitted=sum(1 for session in omitted if not session.removed),
            removed_omitted=sum(1 for session in omitted if session.removed),
        ),
        sessions=[
            _feed_session(session, parents, source.workspace_id, options.workspace_slug)
            for session in visible
        ],
    )


def _feed_session(
    session: SourceSession,
    parents: cabc.Mapping[str, str | None],
    workspace_id: str,
    workspace_slug: str,
) -> FeedSession:
    """Copy one session's approved fields and derive its link and blocker.

    Returns
    -------
    FeedSession
        The exported task record.
    """
    return FeedSession(
        session_id=session.session_id,
        title=session.title[:TITLE_LIMIT],
        link=session_link(
            session.session_id,
            resolve_root_id(session.session_id, parents),
            workspace_id,
            workspace_slug,
        ),
        repo_full_name=session.repo_full_name,
        branch_name=session.branch_name,
        parent_session_id=session.parent_session_id,
        state=session.state,
        freshness=session.freshness,
        stage=session.stage,
        stage_reason=session.stage_reason,
        pull_requests=session.pull_requests,
        last_progress_at=(
            None
            if session.last_observed_at is None
            else _progress_timestamp(session.last_observed_at)
        ),
        blocker=_blocker(session),
    )


def _progress_timestamp(observed_at_ms: int) -> str | None:
    """Convert an observation time in epoch milliseconds to ISO-8601 UTC.

    Returns
    -------
    str or None
        The timestamp, or ``None`` when outside the supported date range.

    Examples
    --------
    >>> _progress_timestamp(1_700_000_000_000)
    '2023-11-14T22:13:20.000+00:00'
    """
    try:
        observed = dt.datetime.fromtimestamp(observed_at_ms / 1000, dt.UTC)
    except OverflowError, ValueError, OSError:
        return None
    return observed.isoformat(timespec="milliseconds")


def _blocker(session: SourceSession) -> FeedBlocker | None:
    """Report current waiting first, then a failed latest turn.

    Activity and workflow stay separate facts: a blocker describes the agent,
    and never implies that a workflow dependency is blocked.

    Returns
    -------
    FeedBlocker or None
        The reason the session needs attention, if any.
    """
    if session.state == "waiting":
        return FeedBlocker(kind="waiting", summary=_WAITING_SUMMARY)
    turn = session.latest_turn
    if turn is None or turn.state != "failed":
        return None
    return FeedBlocker(
        kind="turn_failed", summary=_error_summary(turn.error) or _FAILED_SUMMARY
    )


def _error_summary(error: str | None) -> str:
    """Keep the first non-blank line of failure text within the summary bound.

    Returns
    -------
    str
        A single printable line, or an empty string when nothing usable remains.

    Examples
    --------
    >>> _error_summary("  rate limited  ")
    'rate limited'
    """
    for line in (error or "").splitlines():
        printable = "".join(character for character in line if character.isprintable())
        if stripped := printable.strip():
            return stripped[:BLOCKER_SUMMARY_LIMIT]
    return ""
