"""Regressions for collector enrichment freshness, fairness and metadata fences."""

import asyncio
import typing as typ
from unittest import mock

import pytest
import test_collector_enrichment as support
from storage_support import as_snapshot, opened_store

from ishiban.activity_enrichment import CollectorEnricher
from ishiban.domain import CatalogueEntry, Envelope, ObservedSession, Turn
from ishiban.enrichment_candidates import select_unknown_activity_candidates
from ishiban.protocol import RawSession, RawSessionStatus
from ishiban.session_show import (
    SessionShowMetadata,
    SessionShowReader,
    ShowReadEvidence,
)
from ishiban.storage.enrichment_projections import typed_enrichment_projections

if typ.TYPE_CHECKING:
    import pathlib


def _family_catalogue(*, child_message_at: int = 2_000) -> list[RawSession]:
    """Return the seeded root and child with one controllable message time.

    Returns
    -------
    list[RawSession]
        Two current catalogue rows for a logical family.
    """
    return [
        RawSession(id="root", last_message_at=1_000),
        RawSession(
            id="child", parent_session_id="root", last_message_at=child_message_at
        ),
    ]


@pytest.mark.asyncio
async def test_restart_rechecks_recency_after_message_time_advanced(
    tmp_path: pathlib.Path,
) -> None:
    """A restart must compare the persisted checked timestamp with the catalogue."""
    async with opened_store(tmp_path) as store:
        generation, _ = await support._seed_family_and_solo(store)
        await support._run_enrichment_sweep(store, generation, [])
        fresh = CollectorEnricher(store, "leynos")
        fresh.note_catalogue(_family_catalogue(child_message_at=3_000))
        show_calls: list[str] = []
        read_activity, read_show = support._fake_readers(show_calls)

        await fresh.enrich_once(
            generation, read_activity=read_activity, read_show=read_show
        )

        assert "child" in show_calls, (
            "A newer message time must be re-probed after an enricher restart."
        )


@pytest.mark.asyncio
async def test_message_advance_bypasses_stale_show_cache(
    tmp_path: pathlib.Path,
) -> None:
    """A cached show result cannot be recorded against a newer message time."""
    async with opened_store(tmp_path) as store:
        generation, _ = await support._seed_family_and_solo(store)
        enricher = CollectorEnricher(store, "leynos")
        enricher.note_catalogue(_family_catalogue())
        reader = SessionShowReader("w1", "leynos")
        child_reads = 0

        async def show(session_id: str) -> SessionShowMetadata | None:
            """Return changing child history from the bounded reader's load hook.

            Returns
            -------
            SessionShowMetadata or None
                Verified metadata for the requested session.
            """
            nonlocal child_reads
            await asyncio.sleep(0)
            if session_id == "child":
                child_reads += 1
            return SessionShowMetadata(
                session_id=session_id,
                agent_type="codex",
                agent_config_id="cfg",
                latest_history_at=(
                    "2026-11-09T00:00:00Z"
                    if session_id == "child" and child_reads > 1
                    else "2026-11-08T00:00:00Z"
                ),
            )

        read_activity = support._fake_readers([])[0]

        async def show_with_evidence(
            session_id: str, basis: int, evidence: ShowReadEvidence
        ) -> SessionShowMetadata | None:
            """Carry the captured message evidence into the real show cache.

            Returns
            -------
            SessionShowMetadata or None
                Verified history metadata or unavailable evidence.
            """
            return await reader.read(session_id, basis, evidence=evidence)

        with mock.patch.object(reader, "_read_session", side_effect=show):
            try:
                await enricher.enrich_once(
                    generation,
                    read_activity=read_activity,
                    _show_port=show_with_evidence,
                )
                enricher.note_catalogue(_family_catalogue(child_message_at=3_000))
                await enricher.enrich_once(
                    generation,
                    read_activity=read_activity,
                    _show_port=show_with_evidence,
                )
            finally:
                await reader.close()
        snapshot = as_snapshot(await store.snapshot())
        child = next(row for row in snapshot["sessions"] if row["sessionId"] == "child")
        assert child_reads == 2, "Message advancement must trigger a fresh show read."
        assert child["latestHistoryAt"] == "2026-11-09T00:00:00Z", (
            "New message time must not be attached to stale cached history."
        )


@pytest.mark.parametrize("mode", ["activity", "recency"])
@pytest.mark.asyncio
async def test_unavailable_first_page_does_not_starve_later_candidates(
    mode: str,
) -> None:
    """Repeated failed reads must rotate bounded candidates across sweeps."""
    count = 66
    projections = [
        {
            "sessionId": f"s-{index:03d}",
            "state": "unknown" if mode == "activity" else "idle",
            "removed": False,
            "lastActivityEventId": 1,
            "recencyChecked": False,
        }
        for index in range(count)
    ]
    catalogue = [
        RawSession(
            id=f"s-{index:03d}",
            parent_session_id="s-000" if mode == "recency" and index else None,
            last_message_at=count - index,
        )
        for index in range(count)
    ]
    store = mock.Mock(
        workspace_id="w1",
        snapshot=mock.AsyncMock(return_value={"sessions": projections}),
        restore_activity=mock.AsyncMock(return_value=[]),
    )
    enricher = CollectorEnricher(store, "leynos")
    enricher.note_catalogue(catalogue)
    activity = mock.AsyncMock(return_value=None)
    show = mock.AsyncMock(return_value=None)

    for _ in range(2):
        await enricher.enrich_once(1, read_activity=activity, read_show=show)

    calls = activity.await_args_list if mode == "activity" else show.await_args_list
    assert any(call.args[0] == "s-065" for call in calls), (
        "A later eligible session must be reached after the first bounded page fails."
    )


def test_unarchived_unknown_outranks_archived_sidecar_priority() -> None:
    """Legacy sidecar evidence cannot put archived sessions ahead of live work."""
    projections = [
        {"sessionId": f"arch-{index}", "state": "unknown", "archived": True}
        for index in range(64)
    ]
    projections.append({"sessionId": "live", "state": "unknown", "archived": False})
    catalogue = [
        RawSession(id=str(row["sessionId"]), is_archived=bool(row["archived"]))
        for row in projections
    ]

    selected = select_unknown_activity_candidates(
        typed_enrichment_projections(projections),
        catalogue,
        prioritized_ids=frozenset(str(row["sessionId"]) for row in projections[:-1]),
    )

    assert selected[0].session_id == "live", (
        "Unarchived sessions must precede archived sidecar candidates."
    )


@pytest.mark.asyncio
async def test_quiet_activity_keeps_newer_catalogue_metadata(
    tmp_path: pathlib.Path,
) -> None:
    """An in-flight observe must not restore stale title or archive metadata."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.ingest(support._metadata_envelope("root", 1), generation)
        await store.catalogue(support._catalogue_entry("root"), generation)
        enricher = CollectorEnricher(store, "leynos")
        enricher.note_catalogue([RawSession(id="root")])

        async def observe(
            _session_id: str, _basis: int, _evidence: int | None
        ) -> ObservedSession:
            """Commit newer metadata before returning an older persisted observation.

            Returns
            -------
            ObservedSession
                Stale metadata paired with valid persisted runtime evidence.
            """
            await store.catalogue(
                CatalogueEntry(
                    session_id="root",
                    machine_id="m1",
                    title="New title",
                    archived=True,
                    repo_full_name="leynos/ishiban",
                    branch_name="main",
                    pull_requests=[],
                    stage="planning",
                    stage_reason="No PR.",
                ),
                generation,
            )
            return ObservedSession(
                session_id="root",
                machine_id="m1",
                title="Old title",
                archived=False,
                state="idle",
                source="persisted",
                freshness="synced",
            )

        await enricher.enrich_once(
            generation,
            read_activity=observe,
            read_show=mock.AsyncMock(return_value=None),
        )
        session = as_snapshot(await store.snapshot())["sessions"][0]
        assert (session["title"], session["archived"]) == ("New title", True), (
            "Quiet runtime backfill must preserve the latest catalogue metadata."
        )


@pytest.mark.asyncio
async def test_identical_persisted_snapshot_does_not_reprobe_recency(
    tmp_path: pathlib.Path,
) -> None:
    """A repeated unchanged execution observation cannot invalidate recency."""
    async with opened_store(tmp_path) as store:
        generation, _ = await support._seed_family_and_solo(store)
        show_calls: list[str] = []
        enricher, _ = await support._run_enrichment_sweep(store, generation, show_calls)
        await store.ingest(
            Envelope(
                version=1,
                stream_id="repeat",
                sequence=1,
                observed_at=1_762_901_500_000,
                workspace_id="w1",
                type="snapshot",
                session_id="child",
                session=ObservedSession(
                    session_id="child",
                    machine_id="m1",
                    title="Session child",
                    state="idle",
                    source="persisted",
                    freshness="synced",
                    latest_turn=Turn("turn-child", "completed"),
                ),
            ),
            generation,
        )
        read_activity, read_show = support._fake_readers(show_calls)

        await enricher.enrich_once(
            generation, read_activity=read_activity, read_show=read_show
        )

        assert show_calls.count("child") == 1, (
            "An identical persisted execution must not issue another show probe."
        )


@pytest.mark.asyncio
async def test_polling_prioritizes_new_activity_without_starving_history() -> None:
    """A running newcomer bypasses both rotating queues during stream loss."""
    rows = [
        RawSession(
            id=f"s-{index}",
            last_message_at=100 - index,
            parent_session_id="s-0" if index else None,
        )
        for index in range(12)
    ]
    sessions = [
        {
            "sessionId": row.id,
            "state": "unknown",
            "removed": False,
            "lastActivityEventId": 1,
        }
        for row in rows
    ]
    snapshot = {"collector": {"state": "disconnected"}, "sessions": sessions}
    store = mock.Mock(
        workspace_id="w1",
        snapshot=mock.AsyncMock(return_value=snapshot),
        restore_activity=mock.AsyncMock(return_value=[]),
    )
    enricher = CollectorEnricher(store, "leynos")
    enricher.note_catalogue(rows)
    activity = mock.AsyncMock(return_value=None)
    show = mock.AsyncMock(return_value=None)
    await enricher.enrich_once(1, read_activity=activity, read_show=show)
    rows.append(
        RawSession(
            id="new", status=RawSessionStatus(type="running"), last_message_at=200
        )
    )
    sessions.append({"sessionId": "new", "state": "unknown", "removed": False})
    enricher.note_catalogue(rows)
    activity.reset_mock()
    show.reset_mock()
    await enricher.enrich_once(1, read_activity=activity, read_show=show)
    calls = [call.args[0] for call in activity.await_args_list]
    assert calls[0] == "new", "The running session needs a persisted read first."
    assert "s-2" in calls, "Ordinary probes should continue from the prior page."
    assert len(calls) <= 4, "Limit the delay before newly arrived work."
    assert show.await_count == 2, "Limit historical family reads during polling."

    # The first two active sessions may stay unavailable for many sweeps.
    for index in range(3):
        name = f"active-{index}"
        rows.append(
            RawSession(
                id=name,
                status=RawSessionStatus(type="running"),
                last_message_at=300 + index,
            )
        )
        sessions.append({"sessionId": name, "state": "unknown", "removed": False})
    enricher.note_catalogue(rows)
    activity.reset_mock()
    for _ in range(2):
        await enricher.enrich_once(1, read_activity=activity, read_show=show)
    attempted = {call.args[0] for call in activity.await_args_list}
    assert {"active-0", "active-1", "active-2", "new"} <= attempted, (
        "Unavailable active sessions must not monopolize the priority pair."
    )
