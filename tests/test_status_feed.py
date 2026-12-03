"""The status feed republishes only allowlisted, bounded session facts."""

import typing as typ

import msgspec
import pytest
from status_feed_support import (
    RECENT_WRITE,
    options,
    session,
    without_links,
    workspace_snapshot,
)

from ishiban.status_feed import build_status_feed
from ishiban.status_feed.builder import BLOCKER_SUMMARY_LIMIT, TITLE_LIMIT

if typ.TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion

PRIVATE_FIELDS = (
    "machineId",
    "private-machine",
    "activeTurns",
    "latestTurn",
    "private-turn",
    "userTurnId",
    "lastEventId",
    "lastEvidenceGeneration",
)


def test_feed_document_matches_published_contract(
    snapshot: SnapshotAssertion,
) -> None:
    """The consumer-facing JSON shape changes only by deliberate review."""
    source = _snapshot_with_blockers()
    feed = build_status_feed(source, RECENT_WRITE, options())
    encoded = msgspec.json.format(msgspec.json.encode(feed), indent=2).decode()
    assert without_links(encoded) == snapshot, (
        "The exported JSON contract must stay stable."
    )


def _snapshot_with_blockers() -> dict[str, object]:
    """Combine a running root, a waiting tab and a failed task.

    Returns
    -------
    dict[str, object]
        A snapshot exercising links and both blocker kinds.
    """
    return workspace_snapshot(
        session("root"),
        session("tab", parentSessionId="root", state="waiting"),
        session(
            "failed",
            state="idle",
            latestTurn={"userTurnId": "u9", "state": "failed", "error": "boom"},
            pullRequests=[],
        ),
    )


def test_private_projection_fields_never_reach_the_feed() -> None:
    """Identifiers and turn records outside the allowlist are not exported."""
    source = workspace_snapshot(session(futureSecret="unlisted transcript text"))
    encoded = msgspec.json.encode(
        build_status_feed(source, RECENT_WRITE, options())
    ).decode()
    for private in (*PRIVATE_FIELDS, "futureSecret", "unlisted transcript text"):
        assert private not in encoded, f"{private} must not be published."
    assert '"title":"Compiler repair"' in encoded, "Approved fields stay visible."


def test_archived_and_removed_sessions_are_counted_not_exported() -> None:
    """Omitted history is accounted for so the totals remain auditable."""
    source = workspace_snapshot(
        session("live"),
        session("old", archived=True),
        session("gone", removed=True, archived=True),
    )
    feed = build_status_feed(source, RECENT_WRITE, options())
    assert [item.session_id for item in feed.sessions] == ["live"], (
        "Only current sessions are exported by default."
    )
    assert (feed.counts.archived_omitted, feed.counts.removed_omitted) == (1, 1), (
        "Each omitted session is counted exactly once."
    )
    everything = build_status_feed(source, RECENT_WRITE, options(include_archived=True))
    assert everything.counts.exported == 3, "The archive option exports history."
    assert everything.counts.archived_omitted == 0, "Nothing is then omitted."


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"state": "running"}, None),
        ({"state": "waiting"}, ("waiting", "Lody reports the agent as waiting.")),
        (
            {"state": "idle", "latestTurn": {"state": "failed", "error": None}},
            ("turn_failed", "The latest turn failed."),
        ),
        (
            {
                "state": "idle",
                "latestTurn": {
                    "state": "failed",
                    "error": "\n \nrate limited\x00\nTraceback (most recent call)",
                },
            },
            ("turn_failed", "rate limited"),
        ),
        (
            {
                "state": "waiting",
                "latestTurn": {"state": "failed", "error": "earlier failure"},
            },
            ("waiting", "Lody reports the agent as waiting."),
        ),
    ],
)
def test_blocker_reports_waiting_then_failed_turn(
    fields: dict[str, object], expected: tuple[str, str] | None
) -> None:
    """A blocker names agent attention without copying multi-line output."""
    feed = build_status_feed(
        workspace_snapshot(session("s1", **fields)), RECENT_WRITE, options()
    )
    blocker = feed.sessions[0].blocker
    actual = None if blocker is None else (blocker.kind, blocker.summary)
    assert actual == expected, "The blocker must follow the documented precedence."


def test_long_text_is_bounded() -> None:
    """Oversized titles and failure text cannot grow the exported document."""
    source = workspace_snapshot(
        session(
            title="t" * 1000,
            state="idle",
            latestTurn={"state": "failed", "error": "e" * 5000},
        )
    )
    exported = build_status_feed(source, RECENT_WRITE, options()).sessions[0]
    assert len(exported.title) == TITLE_LIMIT, "Titles are truncated to the bound."
    assert exported.blocker is not None, "The failed turn is still reported."
    assert len(exported.blocker.summary) == BLOCKER_SUMMARY_LIMIT, (
        "Failure summaries are truncated to the bound."
    )


@pytest.mark.parametrize(
    ("observed_at", "expected"),
    [
        (1_700_000_000_000, "2023-11-14T22:13:20.000+00:00"),
        (None, None),
        (10**20, None),
    ],
)
def test_last_progress_is_iso_or_absent(
    observed_at: int | None, expected: str | None
) -> None:
    """Unrepresentable observation times are omitted rather than failing."""
    source = workspace_snapshot(session(lastObservedAt=observed_at))
    feed = build_status_feed(source, RECENT_WRITE, options())
    assert feed.sessions[0].last_progress_at == expected, (
        "Last progress must be a UTC timestamp or absent."
    )


def test_malformed_snapshot_fails_instead_of_exporting_partially() -> None:
    """A contract violation stops the export before any file is written."""
    with pytest.raises(msgspec.ValidationError):
        build_status_feed({"workspaceId": "w1"}, RECENT_WRITE, options())
