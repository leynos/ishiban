"""Unit, property, and persistence tests for live native-background probes."""

import json
import typing as typ
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st
from storage_support import as_snapshot, opened_store

from ishiban.background_tasks import BackgroundTaskTracker
from ishiban.collector import Collector
from ishiban.collector_wiring import CollectorOptions
from ishiban.domain import CatalogueEntry, Envelope, ObservedSession
from ishiban.live_background_probe import (
    LIVE_STATUS_RECENCY_WINDOW_MS,
    MAX_LIVE_STATUS_PROBES,
    LiveBackgroundSweeper,
    decode_native_background_status,
    live_status_candidates,
    read_native_status_outcome,
    select_live_status_candidates,
)
from ishiban.observation import CataloguePage, DiscoveredSession, SessionStatus
from ishiban.protocol import decode_catalogue
from ishiban.public_projection import public_session

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox

    from ishiban.domain import NativeUpdate
    from ishiban.storage import Store


def _status_payload(**overrides: object) -> bytes:
    """Build one serialized ``lody session status --json`` test payload.

    Returns
    -------
    bytes
        UTF-8 encoded JSON object matching Lody's CLI output contract.
    """
    body: dict[str, object] = {
        "ok": True,
        "sessionId": "s1",
        "status": {"type": "idle"},
        "liveStatus": {"state": "running", "source": "machine"},
    }
    body.update(overrides)
    return json.dumps(body).encode("utf-8")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (_status_payload(), True),
        (
            _status_payload(liveStatus={"state": "unknown", "source": "machine"}),
            False,
        ),
        (
            _status_payload(liveStatus={"state": "idle", "source": "machine"}),
            False,
        ),
        (_status_payload(status={"type": "running"}), False),
        (_status_payload(activeTurn={"assistantTurnId": "t1"}), False),
        (_status_payload(ok=False), None),
        (_status_payload(sessionId="other"), None),
        (
            _status_payload(liveStatus={"state": "unavailable", "source": "none"}),
            None,
        ),
        (
            _status_payload(liveStatus={"state": "running", "source": "none"}),
            None,
        ),
    ],
    ids=[
        "idle-with-machine-running-presence",
        "idle-with-unknown-live-status",
        "idle-with-idle-live-status",
        "persisted-running-turn",
        "active-turn-present",
        "ok-false-envelope",
        "foreign-session-id",
        "unavailable-machine",
        "non-machine-running-source",
    ],
)
def test_decode_native_background_status_classifies_session_status_contract(
    raw: bytes, *, expected: bool | None
) -> None:
    """Only idle sessions with machine running presence and no active turn match."""
    assert decode_native_background_status(raw, expected_session_id="s1") is expected, (
        "Decoded native background status must match the Lody CLI contract."
    )


@pytest.mark.parametrize("session_id", ["s-live", "-s-live"])
@pytest.mark.asyncio
async def test_read_native_status_outcome_strips_transport_chatter(
    cmd_mox: CmdMox,
    session_id: str,
) -> None:
    """Transport prelude and trailing detach lines do not break status decoding."""
    payload = _status_payload(sessionId=session_id).decode("utf-8")
    stdout = (
        "[w1] Remote Streams transport attached\n"
        f"{payload}\n"
        "[w1] Remote Streams transport detached\n"
    )
    cmd_mox.mock("lody").with_args(
        "session", "status", "--workspace", "leynos", "--json", "--", session_id
    ).returns(stdout=stdout)
    outcome = await read_native_status_outcome("leynos", session_id)
    assert outcome.status is True, (
        "Machine running presence on an idle session must confirm the status."
    )
    assert outcome.failure_category is None, "A successful read has no failure."


@given(
    ages_ms=st.lists(
        st.integers(min_value=0, max_value=LIVE_STATUS_RECENCY_WINDOW_MS * 3),
        min_size=0,
        max_size=MAX_LIVE_STATUS_PROBES + 20,
    )
)
def test_select_live_status_candidates_enforces_bound_and_priority(
    ages_ms: list[int],
) -> None:
    """Candidate selection caps size, drops stale/terminal rows, orders active first."""
    now_ms = LIVE_STATUS_RECENCY_WINDOW_MS * 4
    sessions = [
        DiscoveredSession(
            id=f"s-{idx:03d}",
            last_message_at=now_ms - age,
            status=SessionStatus(type="idle"),
        )
        for idx, age in enumerate(ages_ms)
    ]
    tracked = frozenset({"s-000"}) if sessions else frozenset()
    selected = select_live_status_candidates(
        live_status_candidates(sessions),
        stages={},
        tracked_active=tracked,
        now_ms=now_ms,
    )
    assert len(selected) <= MAX_LIVE_STATUS_PROBES, "Sweep size must remain bounded."
    if tracked:
        assert selected[0] == "s-000", (
            "Previously active holds must be re-checked first."
        )


def test_select_live_status_candidates_filters_archived_running_and_terminal() -> None:
    """Archived, running, merged, closed, and stale sessions are skipped."""
    now_ms = 2_000_000_000_000
    recent = now_ms - 60_000
    stale = now_ms - LIVE_STATUS_RECENCY_WINDOW_MS - 1
    sessions = [
        DiscoveredSession(
            id="s-ok-newer",
            last_message_at=recent,
            status=SessionStatus(type="idle"),
        ),
        DiscoveredSession(
            id="s-ok-older",
            last_message_at=recent - 10_000,
            status=SessionStatus(type="idle"),
        ),
        DiscoveredSession(
            id="s-archived",
            is_archived=True,
            last_message_at=recent,
            status=SessionStatus(type="idle"),
        ),
        DiscoveredSession(
            id="s-running",
            last_message_at=recent,
            status=SessionStatus(type="running"),
        ),
        DiscoveredSession(
            id="s-merged",
            last_message_at=recent,
            status=SessionStatus(type="idle"),
        ),
        DiscoveredSession(
            id="s-stale",
            last_message_at=stale,
            status=SessionStatus(type="idle"),
        ),
        DiscoveredSession(
            id="s-tracked-stale",
            last_message_at=stale,
            status=SessionStatus(type="idle"),
        ),
    ]
    selected = select_live_status_candidates(
        live_status_candidates(sessions),
        stages={"s-merged": "merged", "s-ok-newer": "refine"},
        tracked_active=frozenset({"s-tracked-stale"}),
        now_ms=now_ms,
    )
    assert selected == ["s-tracked-stale", "s-ok-newer", "s-ok-older"], (
        "Tracked holds come first, followed by recent active-stage idle sessions."
    )


def test_decode_catalogue_accepts_float_last_message_at() -> None:
    """Lody catalogue rows with fractional millisecond timestamps decode cleanly."""
    payload = json.dumps({
        "ok": True,
        "workspaceId": "w1",
        "sessions": [
            {
                "id": "s-float",
                "title": "Fractional timestamp",
                "lastMessageAt": 1_796_837_750_297.5,
                "status": {"type": "idle"},
            }
        ],
    }).encode("utf-8")
    catalogue = decode_catalogue(payload)
    assert catalogue.sessions[0].last_message_at == pytest.approx(
        1_796_837_750_297.5
    ), "CataloguePage decoding must accept JS floating-point epoch timestamps."
    selected = select_live_status_candidates(
        live_status_candidates(catalogue.sessions),
        stages={},
        tracked_active=frozenset(),
        now_ms=1_796_837_800_000,
    )
    assert selected == ["s-float"], (
        "Float lastMessageAt timestamps must qualify for live-status sweeping."
    )


async def _first_public_session(store: Store) -> dict[str, object]:
    """Read the store's first session projection through ``public_session``.

    Returns
    -------
    dict[str, object]
        Public API view of the first session in the current snapshot.
    """
    row = as_snapshot(await store.snapshot())["sessions"][0]
    return public_session(typ.cast("dict[str, object]", row))


async def _seed_idle_session(store: Store, entry: CatalogueEntry, now_ms: int) -> int:
    """Seed one catalogue entry and persisted idle observation in ``store``.

    Returns
    -------
    int
        The collector generation created for the seeded records.
    """
    generation = await store.begin_generation()
    await store.catalogue(entry, generation)
    await store.ingest(
        Envelope(
            1,
            "stream-1",
            1,
            now_ms,
            "w1",
            "session.changed",
            entry.session_id,
            ObservedSession(
                session_id=entry.session_id,
                machine_id=entry.machine_id,
                title=entry.title,
                state="idle",
                source="persisted",
                freshness="synced",
            ),
        ),
        generation,
    )
    return generation


@pytest.mark.asyncio
async def test_live_background_sweeper_persists_and_clears_native_background(
    tmp_path: pathlib.Path,
) -> None:
    """Sweeper updates projections only on state changes and clears when done."""
    now_ms = 1_796_838_000_000
    tracker = BackgroundTaskTracker()
    sweeper = LiveBackgroundSweeper("leynos", "lody", tracker, clock_ms=lambda: now_ms)
    raw = DiscoveredSession(
        id="s1",
        machine_id="m1",
        title="Wireframe client",
        last_message_at=now_ms - 60_000,
        status=SessionStatus(type="idle"),
    )
    entry = CatalogueEntry(
        session_id="s1",
        machine_id="m1",
        title="Wireframe client",
        archived=False,
        repo_full_name="leynos/wireframe",
        branch_name="issue-1031",
        pull_requests=[],
        stage="refine",
        stage_reason="Non-plan PR is ready for review.",
    )

    async with opened_store(tmp_path) as store:
        generation = await _seed_idle_session(store, entry, now_ms)
        sweeper.note_catalogue([raw], {"s1": entry})

        async def _persist(update: NativeUpdate) -> None:
            """Persist one sweeper update for the active generation."""
            await store.catalogue(update.entry, generation)

        active_probe = mock.AsyncMock(return_value=True)
        inactive_probe = mock.AsyncMock(return_value=False)

        assert await sweeper.sweep_once(_persist, read_status=active_probe) == 1, (
            "First active sweep must persist the native_background source."
        )
        assert await sweeper.sweep_once(_persist, read_status=active_probe) == 0, (
            "Unchanged active state must not rewrite the projection."
        )
        active_view = await _first_public_session(store)
        assert active_view["state"] == "awaiting_background", (
            "Idle session with native background work must project awaiting_background."
        )
        assert active_view["backgroundTaskSources"] == ["native_background"], (
            "Public projection must record native_background provenance."
        )

        assert await sweeper.sweep_once(_persist, read_status=inactive_probe) == 1, (
            "Clearing native background work must persist the transition back to idle."
        )
        cleared_view = await _first_public_session(store)
        assert cleared_view["state"] == "idle", (
            "Clearing native background work must return the session to idle."
        )
        assert cleared_view["backgroundTaskSources"] == [], (
            "Cleared session must report no remaining background-task sources."
        )


@pytest.mark.asyncio
async def test_collector_restart_hydrates_persisted_native_background(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restarted collector preserves persisted native_background before sweeping."""
    now_ms = 1_796_838_000_000
    entry = CatalogueEntry(
        session_id="s1",
        machine_id="m1",
        title="Wireframe client",
        archived=False,
        repo_full_name="leynos/wireframe",
        branch_name="issue-1031",
        pull_requests=[],
        stage="refine",
        stage_reason="Non-plan PR is ready for review.",
        has_background_task=True,
        background_task_sources=["native_background"],
    )
    monkeypatch.setattr(
        "ishiban.collector.read_background_tasks", mock.AsyncMock(return_value=None)
    )
    async with opened_store(tmp_path) as store:
        await _seed_idle_session(store, entry, now_ms)

        restarted = Collector(store, "leynos", options=CollectorOptions(github=False))
        restarted.generation = await store.begin_generation()
        await restarted._refresh_once(
            CataloguePage(
                ok=True,
                workspace_id="w1",
                sessions=[
                    DiscoveredSession(
                        id="s1",
                        machine_id="m1",
                        title="Wireframe client",
                        repo_full_name="leynos/wireframe",
                        branch_name="issue-1031",
                        status=SessionStatus(type="idle"),
                    )
                ],
            )
        )
        view = await _first_public_session(store)
        assert view["state"] == "awaiting_background", (
            "Restart reconciliation must retain persisted awaiting_background state."
        )
        assert view["backgroundTaskSources"] == ["native_background"], (
            "Restart reconciliation must hydrate native_background before sweeping."
        )
