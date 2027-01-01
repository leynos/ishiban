"""Prove which stored sessions may be read, and with which read."""

import dataclasses as dc
from unittest import mock

import pytest

from ishiban.background_policy import LIVE_STATUS_RECENCY_WINDOW_MS
from ishiban.collector_polls import poll_routes
from ishiban.quiet_queue import PollKind, SessionActivity
from ishiban.quiet_selection import (
    PollRoutes,
    QuietRow,
    QuietScope,
    quiet_seconds,
    quiet_session,
)
from ishiban.runtime_evidence import ProjectionEvidence
from ishiban.session_reads import ReadCapabilities
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.quiet_rows import quiet_row

NOW_MS = 1_796_840_000_000
SCOPE = QuietScope(
    routes=PollRoutes(has_lody=True),
    generation=2,
    now_ms=NOW_MS,
    idle_ids=frozenset({"s1"}),
    published_ids=frozenset({"s1"}),
)


def _row(state: str = "idle", **changes: object) -> QuietRow:
    """Build a recent primary session seen by the previous generation.

    Returns
    -------
    QuietRow
        The row with any named field replaced.
    """
    row = QuietRow(
        provider=LEGACY_PROVIDER,
        session_id="s1",
        activity=SessionActivity(state=state, turn=None, last_message_at=NOW_MS - 1),
        evidence=ProjectionEvidence(
            removed=False, state=state, evidence_generation=1, activity_watermark=1
        ),
        stage="building",
    )
    return dc.replace(row, **changes)


@pytest.mark.parametrize(
    ("row", "scope", "expected"),
    [
        (_row("running"), SCOPE, PollKind.REPAIR),
        (_row("running"), dc.replace(SCOPE, generation=1), None),
        (_row("running"), dc.replace(SCOPE, idle_ids=frozenset()), None),
        (_row("running", provider="peer"), SCOPE, None),
        (_row("unknown"), SCOPE, PollKind.ACTIVITY),
        (_row("unknown", provider="peer"), SCOPE, None),
        (_row("idle"), SCOPE, PollKind.BACKGROUND),
        (_row("idle", stage="merged"), SCOPE, None),
        (_row("idle", stage="closed"), SCOPE, None),
        (_row("idle"), dc.replace(SCOPE, published_ids=frozenset()), None),
        (_row("idle", provider="peer"), SCOPE, None),
    ],
    ids=[
        "stale-active",
        "current-generation",
        "catalogue-not-idle",
        "peer-never-repaired",
        "unknown",
        "unknown-without-reader",
        "idle",
        "merged",
        "closed",
        "unpublished",
        "idle-without-reader",
    ],
)
def test_each_session_gets_the_one_read_that_can_help(
    row: QuietRow, scope: QuietScope, expected: PollKind | None
) -> None:
    """Choose a read from the stored state, the catalogue and the readers."""
    session = quiet_session(row, scope)
    assert session is not None, "Keep a live session."
    assert session.kind is expected, f"Unexpected read for {row}"


@pytest.mark.parametrize(
    ("age_ms", "has_background_work", "expected"),
    [
        (LIVE_STATUS_RECENCY_WINDOW_MS, False, True),
        (LIVE_STATUS_RECENCY_WINDOW_MS + 1, False, False),
        (LIVE_STATUS_RECENCY_WINDOW_MS + 1, True, True),
    ],
)
def test_the_window_keeps_old_sessions_only_while_work_shows(
    age_ms: int, *, has_background_work: bool, expected: bool
) -> None:
    """A visible background label must stay clearable after the window."""
    activity = SessionActivity(state="idle", turn=None, last_message_at=NOW_MS - age_ms)
    row = _row(activity=activity, has_background_work=has_background_work)
    session = quiet_session(row, SCOPE)
    assert session is not None, "Keep a live session."
    assert session.is_recent is expected, f"Age {age_ms} ms"


@pytest.mark.parametrize(
    ("last_message_at", "changed_at", "expected"),
    [
        (NOW_MS - 5000, None, 5.0),
        (NOW_MS + 5000, None, 0.0),
        (None, None, 0.0),
        (NOW_MS - 9_000_000, NOW_MS - 7000, 7.0),
        (NOW_MS - 5000, NOW_MS - 9_000_000, 5.0),
    ],
    ids=["message", "clock-ahead", "undated", "later-change", "later-message"],
)
def test_the_wait_counts_from_the_latest_known_change(
    last_message_at: float | None, changed_at: float | None, expected: float
) -> None:
    """An old message must not hide a recent change of state."""
    activity = SessionActivity(state="idle", turn=None, last_message_at=last_message_at)
    session = quiet_session(_row(activity=activity, changed_at=changed_at), SCOPE)
    assert session is not None, "Keep a live session."
    assert quiet_seconds(session, NOW_MS) == pytest.approx(expected), (
        "Measure from the later of the two."
    )


def test_routes_follow_the_readers_that_exist() -> None:
    """A source without Lody repairs nothing and uses only its own readers."""

    async def read(*_: object) -> None:
        """Stand in for one configured operation."""

    peers = {("peer", "local"): ReadCapabilities(activity=read)}
    assert poll_routes(peers, has_lody=False) == PollRoutes(
        activity=frozenset({("peer", "local")})
    ), "Offer only the peer's activity reader."
    assert poll_routes({}, has_lody=True) == PollRoutes(has_lody=True), (
        "The default source can answer every kind of poll."
    )


def test_routes_keep_what_any_workspace_reader_can_do() -> None:
    """A second workspace must not hide what a provider's first reader offers."""
    reader = mock.AsyncMock()
    activity = (("peer", "w1"), ReadCapabilities(activity=reader))
    background = (("peer", "w2"), ReadCapabilities(background=reader))
    expected = PollRoutes(
        activity=frozenset({("peer", "w1")}),
        background=frozenset({("peer", "w2")}),
    )
    for entries in ([activity, background], [background, activity]):
        assert poll_routes(dict(entries), has_lody=False) == expected, (
            "Combine the readers in either order."
        )


@pytest.mark.parametrize(("state", "workspace"), [("idle", "w1"), ("unknown", "w2")])
def test_a_peer_cannot_borrow_another_workspaces_reader(
    state: str, workspace: str
) -> None:
    """The same provider offers a different capability in each workspace."""
    ports = {
        ("peer", "w1"): ReadCapabilities(activity=mock.AsyncMock()),
        ("peer", "w2"): ReadCapabilities(background=mock.AsyncMock()),
    }
    scope = dc.replace(SCOPE, routes=poll_routes(ports, has_lody=False))
    row = _row(state, provider="peer", upstream_workspace=workspace)
    session = quiet_session(row, scope)
    assert session is not None, "Keep a live session."
    assert session.kind is None, "Reject an unsupported workspace."


@pytest.mark.parametrize("flag", ["archived", "removed"])
def test_inactive_rows_cannot_enter_the_queue(flag: str) -> None:
    """A scan from any adapter must exclude archived or removed sessions."""
    row = quiet_row({"sessionId": "s1", "state": "unknown", flag: True})
    assert row is not None, "Keep the facts until selection."
    assert quiet_session(row, SCOPE) is None, "Only live sessions may join."
