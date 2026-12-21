"""Exercise provider isolation through the API, collector and SQLite registry."""

import json
import typing as typ
from unittest import mock

import msgspec
import pytest
import storage_support as support
from falcon import testing
from test_live_background_regressions import _recent_session
from test_source_replay import _snapshot

from ishiban import domain
from ishiban.api import create_app
from ishiban.api_readers import ApiReaders
from ishiban.collector import Collector
from ishiban.collector_wiring import CollectorOptions
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.lazy_activity import LazyActivity
from ishiban.session_read_diagnostics import READ_EVENTS
from ishiban.session_reads import ReadCapabilities, ReadStatus, SessionReads
from ishiban.session_registry import ExternalSessionRef
from ishiban.stale_active_candidates import IdleCatalogueRow
from ishiban.storage.session_queries import session_queries

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store


def _activities(response: testing.Result) -> dict[str, typ.Any]:
    """Index the independently completed batch frames by public ID.

    Returns
    -------
    dict[str, Any]
        For example, failed members retain their own null entry.
    """
    return {
        frame["sessionId"]: frame["session"]
        for frame in map(json.loads, response.content.splitlines())
    }


async def _remote(store: Store, instance: str) -> str:
    """Publish an unknown upstream s1 into a different workspace.

    Returns
    -------
    str
        The instance's opaque public identity.
    """
    journal = store.journal(instance, upstream_workspace="remote")
    generation = await journal.begin_generation()
    await journal.ingest(
        msgspec.structs.replace(_snapshot(1), workspace_id="remote"), generation
    )
    ids = await store.registry.bind(ExternalSessionRef(instance, "remote", "s1"))
    return ids.session_id


async def _owner_row(store: Store) -> tuple[str, domain.SessionProjection]:
    """Seed an upstream owner and return its public row.

    Returns
    -------
    tuple[str, domain.SessionProjection]
        The assigned identity and its initial stored evidence.
    """
    public = await _remote(store, "local")
    row = await session_queries(store).projection(public)
    assert row, "Require an owned session."
    return public, row


@pytest.mark.asyncio
async def test_colliding_ids_use_distinct_owners_in_one_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local success, default success and offline sessions remain independent."""
    legacy = mock.AsyncMock(return_value=support.observed_session())
    local = mock.AsyncMock(return_value=support.observed_session(state="idle"))
    monkeypatch.setattr(LazyActivity, "read", legacy)
    wrong_workspace = mock.AsyncMock()
    sources = ApiReaders(
        providers={
            ("local", "remote"): ReadCapabilities(activity=local),
            ("offline", "w1"): ReadCapabilities(activity=wrong_workspace),
        }
    )
    async with support.opened_store(tmp_path) as store:
        await store.ingest(_snapshot(1), await store.begin_generation())
        public = await _remote(store, "local")
        offline = await _remote(store, "offline")
        before = await store.snapshot()
        async with testing.ASGIConductor(create_app(store, sources=sources)) as api:
            response = await api.simulate_post(
                "/api/v1/sessions/activity",
                json={"sessionIds": ["s1", public, offline, "missing"]},
            )
            results = _activities(response)
            assert results["s1"]["state"] == "running", "Legacy projection was lost."
            assert results[public]["state"] == "idle", "Keep local activity separate."
            assert results[public]["sessionId"] == public, "Never expose the raw ID."
            assert results[offline] is results["missing"] is None, "No fallback."
            cached = await api.simulate_get(f"/api/v1/sessions/{public}/activity")
            assert cached.json["session"] == results[public], (
                "Restore the local sidecar."
            )
            assert await store.snapshot() == before, "Lazy reads must stay off journal."
    legacy.assert_awaited_once_with("s1", mock.ANY)
    local.assert_awaited_once_with("s1", mock.ANY)
    wrong_workspace.assert_not_awaited()


@pytest.mark.asyncio
async def test_partial_empty_and_unsupported_remain_distinct(tmp_path: Path) -> None:
    """An unnamed configuration and a verified empty history carry facts."""
    detail = domain.AgentDetails("agent", "config")
    show = domain.SessionShowMetadata("s1", None, None, None)
    ports = ReadCapabilities(
        agent=mock.AsyncMock(return_value=detail),
        recency=mock.AsyncMock(return_value=show),
    )
    async with support.opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        reads = SessionReads(session_queries(store), {("local", "remote"): ports})
        agent = await reads.lookup(public, row, lambda p: p.agent, show=True)
        recency = await reads.lookup(public, row, lambda p: p.recency, show=True)
        activity = await reads.lookup(public, row, lambda p: p.activity, show=False)
        missing = await reads.lookup("missing", row, lambda p: p.activity, show=False)
        assert (
            await SessionReads(session_queries(store), {}).lookup(
                public, row, lambda p: p.agent, show=True
            )
        ).status == ReadStatus.UNAVAILABLE, "An absent instance is offline."
    assert agent.status == ReadStatus.PARTIAL, "Keep the agent outcome explicit."
    assert agent.value == detail, "Keep the known configuration ID on a partial result."
    assert recency.status == ReadStatus.EMPTY, "Keep the recency outcome explicit."
    assert recency.value == show, "An empty history must remain verified."
    assert activity.status == ReadStatus.UNSUPPORTED, "The owner lacks activity."
    assert missing.status == ReadStatus.MISSING, "Missing ownership is distinct."


@pytest.mark.asyncio
async def test_late_read_rejects_new_execution_and_foreign_session(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A new execution fence or mismatched upstream identity discards evidence."""
    async with support.opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        journal = store.journal("local", upstream_workspace="remote")
        generation = await journal.begin_generation()
        caplog.clear()

        async def late(session_id: str, _basis: int) -> domain.AgentDetails:
            """Advance the actual journal before returning the stale detail.

            Returns
            -------
            domain.AgentDetails
                A label that no longer belongs to the current execution.
            """
            assert session_id == "s1", "Route to the external identity."
            options = support.EventOptions(session=support.observed_session())
            event = support.envelope(2, options=options)
            await journal.ingest(
                msgspec.structs.replace(event, workspace_id="remote"), generation
            )
            return domain.AgentDetails("old")

        foreign = domain.SessionShowMetadata("other", None, None, None)
        recency = mock.AsyncMock(return_value=foreign)
        ports = ReadCapabilities(agent=late, recency=recency)
        reads = SessionReads(
            session_queries(store), {("local", "remote"): ports}, events=READ_EVENTS
        )
        with caplog.at_level("DEBUG", logger="ishiban.session_reads"):
            mismatch = await reads.lookup(public, row, lambda p: p.recency, show=True)
        result = await reads.lookup(public, row, lambda p: p.agent, show=True)
    assert len(caplog.records) == 1, "Report the rejected response exactly once."
    assert caplog.records[0].levelname == "DEBUG", "Keep rejection at debug level."
    assert "category=invalid_payload" in caplog.text, "Explain the discarded result."
    assert "other" not in caplog.text, "Suppress the foreign session identity."
    assert mismatch.status == ReadStatus.UNAVAILABLE, "Reject a different upstream ID."
    assert result.status == ReadStatus.STALE, "Keep the result outcome explicit."
    assert result.value is None, (
        "A late response must not expose details at a newer execution revision."
    )


@pytest.mark.asyncio
async def test_legacy_workers_skip_remote_candidates(tmp_path: Path) -> None:
    """A remote candidate can never start a native child or a legacy sweep read."""
    async with support.opened_store(tmp_path) as store:
        public = await _remote(store, "local")
        collector = Collector.primary(
            store, "workspace", options=CollectorOptions(github=False)
        )
        generation = await store.begin_generation()
        sessions = [_recent_session(public, 2_000_000_000_000)]
        collector.activity_enrichment.replace_catalogue(sessions)
        collector.live_background.note_catalogue(sessions, {})
        activity = mock.AsyncMock(return_value=None)
        status = mock.AsyncMock(return_value=True)
        await collector.activity_enrichment.enrich_once(
            generation, readers=InjectedReaderPorts(activity, mock.AsyncMock())
        )
        await collector.live_background.sweep_once(mock.AsyncMock(), read_status=status)
    activity.assert_not_awaited()
    status.assert_not_awaited()


@pytest.mark.asyncio
async def test_stale_active_never_reconciles_another_owner(tmp_path: Path) -> None:
    """An idle catalogue conflict cannot send a remote ID to legacy status."""
    targeted = mock.Mock(read_outcome=mock.AsyncMock(), close=mock.AsyncMock())
    options = CollectorOptions(
        github=False, stale_active_reader_factory=lambda: targeted
    )
    async with support.opened_store(tmp_path) as store:
        local = store.journal("local")
        active = support.envelope(
            1, options=support.EventOptions(session=support.observed_session())
        )
        await local.ingest(active, await local.begin_generation())
        ids = await store.registry.bind(ExternalSessionRef("local", "w1", "s1"))
        await store.begin_generation()
        generation = await store.begin_generation()
        worker = Collector.primary(store, "workspace", options=options).stale_active
        worker.note_catalogue([
            IdleCatalogueRow(ids.session_id, is_archived=False, last_message_at=1)
        ])
        candidates = await worker._advance_candidate_page(generation)
        assert [item.session_id for item in candidates] == [ids.session_id], (
            "The remote projection must exercise the stale candidate path."
        )
        assert await worker.reconcile_once(generation) == 0, "Reject a foreign owner."
    targeted.read_outcome.assert_not_awaited()
    targeted.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_api_reconnect_fences_late_and_cached_activity(tmp_path: Path) -> None:
    """A reconnect invalidates cached evidence despite an unchanged projection."""
    async with support.opened_store(tmp_path) as store:
        public = await _remote(store, "local")
        journal = store.journal("local", upstream_workspace="remote")
        answers: dict[int, str] = {}
        calls = 0

        async def cached(_session_id: str, revision: int) -> domain.ObservedSession:
            """Reconnect mid-read, then cache each following answer by revision.

            Returns
            -------
            domain.ObservedSession
                A different execution state on the third connection.
            """
            nonlocal calls
            calls += 1
            if calls == 1:
                await journal.begin_generation()
            state = answers.setdefault(revision, "idle" if calls < 3 else "running")
            return support.observed_session(state=state)

        sources = ApiReaders(
            providers={("local", "remote"): ReadCapabilities(activity=cached)}
        )
        path = f"/api/v1/sessions/{public}/activity"
        async with testing.ASGIConductor(create_app(store, sources=sources)) as api:
            late = await api.simulate_get(path)
            assert late.json["session"] is None, "Reject the old worker's response."
            first = await api.simulate_get(path)
            assert first.json["session"]["state"] == "idle", "Read current evidence."
            assert (await api.simulate_get(path)).json == first.json, (
                "Restore the sidecar."
            )
            await journal.begin_generation()
            snapshot = await api.simulate_get("/api/v1/snapshot")
            assert snapshot.json["sessions"][0]["state"] == "unknown", (
                "Discard a stale overlay."
            )
            fresh = await api.simulate_get(path)
            assert fresh.json["session"]["state"] == "running", (
                "Invalidate callback cache."
            )
            assert calls == len(answers) == 3, "One lookup per generation."


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["decode", "unknown", "metadata"])
async def test_malformed_owner_cannot_abort_activity_batch(
    tmp_path: Path, failure: str
) -> None:
    """Ineligible activity is unavailable only for its own batch member."""
    malformed = mock.AsyncMock()
    match failure:
        case "decode":
            malformed.configure_mock(side_effect=msgspec.DecodeError("malformed"))
        case "unknown":
            malformed.configure_mock(
                return_value=support.observed_session(state="unknown")
            )
        case "metadata":
            malformed.configure_mock(
                return_value=support.observed_session(source="metadata")
            )
    healthy = mock.AsyncMock(return_value=support.observed_session())
    sources = ApiReaders(
        providers={
            ("bad", "remote"): ReadCapabilities(activity=malformed),
            ("good", "remote"): ReadCapabilities(activity=healthy),
        }
    )
    async with support.opened_store(tmp_path) as store:
        bad = await _remote(store, "bad")
        good = await _remote(store, "good")
        async with testing.ASGIConductor(create_app(store, sources=sources)) as api:
            response = await api.simulate_post(
                "/api/v1/sessions/activity", json={"sessionIds": [bad, good]}
            )
            results = _activities(response)
            single = await api.simulate_get(f"/api/v1/sessions/{bad}/activity")
            assert single.json["session"] is None, "Never cache ineligible evidence."
            assert results[bad] is None, "Return one unavailable member."
            assert results[good]["state"] == "running", "Keep the successful sibling."


@pytest.mark.asyncio
async def test_delayed_sidecar_save_cannot_replace_a_newer_generation(
    tmp_path: Path,
) -> None:
    """A reconnect may occur between validating a callback and saving its result."""
    async with support.opened_store(tmp_path) as store:
        public = await _remote(store, "local")
        row = await store.session_projection(public)
        assert row, "Read the original sidecar input."
        journal = store.journal("local", upstream_workspace="remote")
        current = await journal.begin_generation()
        await store.remember_activity({
            **row,
            "state": "running",
            "_sourceGeneration": current,
        })
        await store.remember_activity({
            **row,
            "state": "idle",
            "_sourceGeneration": current - 1,
        })
        restored = (await store.restore_activity([row]))[0]
        assert restored["state"] == "running", (
            "A late save cannot evict a fresh result."
        )
        assert "_sourceGeneration" not in restored, "Keep the generation private."


async def _pending_legacy_activity(
    store: Store,
) -> tuple[dict[str, object], dict[str, object]]:
    """Prepare a lazy observation to submit after the next reconnect.

    Returns
    -------
    tuple of dict
        The original projection and a pending idle result from its generation.
    """
    first = await store.begin_generation()
    await store.ingest(_snapshot(1), first)
    row = await store.session_projection("s1")
    assert row, "Seed a legacy session with unknown activity."
    return row, {**row, "state": "idle", "_sourceGeneration": first}


@pytest.mark.asyncio
@pytest.mark.parametrize("newer_save", [False, True])
async def test_legacy_reconnect_rejects_pending_saves_but_retains_accepted_evidence(
    tmp_path: Path, *, newer_save: bool
) -> None:
    """Only already accepted legacy evidence may survive a collector restart."""
    async with support.opened_store(tmp_path) as store:
        row, pending = await _pending_legacy_activity(store)
        second = await store.begin_generation()
        if newer_save:
            accepted = await store.remember_activity({
                **row,
                "state": "running",
                "_sourceGeneration": second,
            })
            assert accepted, "Accept a result from the current worker."
        delayed = await store.remember_activity(pending)
        assert delayed is None, "Do not acknowledge a superseded save."
        await store.begin_generation()
    async with support.opened_store(tmp_path) as restarted:
        restored = (await restarted.restore_activity([row]))[0]
        expected = "running" if newer_save else "unknown"
        assert restored["state"] == expected, "Only accepted evidence survives."
        assert "_sourceGeneration" not in restored, "Keep the fence private."
