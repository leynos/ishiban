"""On-demand activity enriches responses without changing the durable journal."""

import typing as typ
from unittest import mock

import pytest
from batch_activity_support import seed_unknown_sessions
from diagnostic_assertions import assert_warning_contract
from falcon import testing
from read_count_assertions import counted_reads
from sqlalchemy.exc import OperationalError
from storage_support import (
    EventOptions,
    as_snapshot,
    envelope,
    legacy_reads,
    observed_session,
    opened_store,
)

from ishiban import activity_resolution
from ishiban.activity_resolution import (
    ActivityResolution,
    ActivityResolutionOptions,
)
from ishiban.activity_sidecar import activity_resolver
from ishiban.api import create_app
from ishiban.diagnostics import identity_tag
from ishiban.domain import ObservedSession, Turn
from ishiban.lazy_activity import LazyActivity
from ishiban.session_reads import (
    ReadCapabilities,
    ReadStatus,
    SessionReads,
    UpstreamSessionMissingError,
)
from ishiban.storage.session_queries import captured_projection, projection_row

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_lazy_activity_keeps_the_journal_cursor_and_evidence_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An on-demand read changes only the HTTP response, not persisted activity."""
    lookup = mock.AsyncMock(
        return_value=ObservedSession(
            session_id="s1",
            source="persisted",
            freshness="synced",
            state="running",
            latest_turn=Turn("u1", "running"),
        )
    )
    monkeypatch.setattr(LazyActivity, "read", lookup)
    monkeypatch.setattr(
        activity_resolution.time, "time_ns", lambda: 1_700_000_000_456_999_999
    )
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1"])
        baseline = as_snapshot(await store.snapshot())
        async with testing.ASGIConductor(create_app(store)) as conductor:
            response = await conductor.simulate_get("/api/v1/sessions/s1/activity")
            after = as_snapshot(await store.snapshot())
            projected = response.json["session"]
            assert projected["title"] == baseline["sessions"][0]["title"], (
                "An activity lookup must not erase catalogue metadata."
            )
            assert projected["state"] == "running", (
                "The lazy result must resolve activity."
            )
            assert projected["activitySource"] == "lazy", (
                "Lazy evidence must be labelled."
            )
            assert projected["lastObservedAt"] == 1_700_000_000_456, (
                "The default clock must stamp accepted reads in epoch milliseconds."
            )
            assert projected["lastEvidenceGeneration"] is None, (
                "An API read must not invent a durable collector generation."
            )
            assert projected["lastEventId"] == baseline["sessions"][0]["lastEventId"], (
                "Lazy enrichment must preserve the mark's event revision."
            )
            assert after == baseline, (
                "The reader must leave every journal fact untouched."
            )
        lookup.assert_awaited_once_with(
            "s1", baseline["sessions"][0].get("lastActivityEventId", 0)
        )


@pytest.mark.asyncio
async def test_injected_epoch_clock_persists_exact_milliseconds_without_journal_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fixed observation timestamp survives sidecar reopen without journal writes."""
    lookup = mock.AsyncMock(
        return_value=ObservedSession(
            session_id="s1",
            source="persisted",
            freshness="synced",
            state="running",
        )
    )
    monkeypatch.setattr(LazyActivity, "read", lookup)
    clock_ns = mock.Mock(return_value=1_700_000_000_123_999_999)
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1"])
        baseline = await store.snapshot()
        events_before = await store.events(0)
        result = await activity_resolver(
            store,
            legacy_reads(
                store, ReadCapabilities(activity=LazyActivity("w1", "w1").read)
            ),
        ).resolve_and_remember_activity(
            "s1",
            options=ActivityResolutionOptions(clock_ns=clock_ns),
        )
        assert result.status == ReadStatus.AVAILABLE, "Record the live read."
        assert result.projection is not None, (
            "A valid persisted read must resolve activity."
        )
        assert (
            projection_row(result.projection)["lastObservedAt"] == 1_700_000_000_123
        ), "The injected epoch nanoseconds must be truncated to milliseconds."
        assert await store.snapshot() == baseline, (
            "Lazy activity must not change the durable snapshot or cursor."
        )
        assert await store.events(0) == events_before, (
            "Lazy activity must not append a source journal event."
        )
    lookup.assert_awaited_once()
    clock_ns.assert_called_once_with()

    async with opened_store(tmp_path) as store:
        previous = await store.session_projection("s1")
        assert previous is not None, "The journal session must survive reopening."
        restored = (await store.restore_activity([previous]))[0]
        assert restored["lastObservedAt"] == 1_700_000_000_123, (
            "The same timestamp must survive a sidecar reopen."
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status", [ReadStatus.UNAVAILABLE, ReadStatus.MISSING, ReadStatus.STALE]
)
async def test_unresolved_activity_preserves_the_owner_outcome(
    tmp_path: Path, status: ReadStatus
) -> None:
    """An absent owner result must not read the clock or enter the sidecar."""
    clock_ns = mock.Mock()
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        session = observed_session(state="unknown", source="metadata")
        await store.ingest(
            envelope(1, options=EventOptions(session=session)), generation
        )

        async def read(_identity: str, _revision: int) -> ObservedSession | None:
            """Simulate an unavailable owner, confirmed absence or a late answer.

            Returns
            -------
            ObservedSession or None
                A late observation or no evidence.

            Raises
            ------
            UpstreamSessionMissingError
                If the owner confirms absence.
            """
            match status:
                case ReadStatus.MISSING:
                    raise UpstreamSessionMissingError
                case ReadStatus.STALE:
                    await store.begin_generation()
                    return observed_session()
                case _:
                    return None

        with mock.patch.object(store, "remember_activity") as remember:
            outcome = await activity_resolver(
                store,
                legacy_reads(store, ReadCapabilities(activity=read)),
            ).resolve_and_remember_activity(
                "s1",
                options=ActivityResolutionOptions(clock_ns=clock_ns),
            )
        assert outcome.status == status, "Retain the reason the owner read failed."
        assert outcome.projection is None, "Never expose an unresolved read."
        remember.assert_not_awaited()
    clock_ns.assert_not_called()


@pytest.mark.asyncio
async def test_known_and_missing_sessions_do_not_read_live_or_write_sidecar(
    tmp_path: Path,
) -> None:
    """A known GET with or without its fallback stays a stored query."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.ingest(
            envelope(
                1,
                options=EventOptions(
                    session=ObservedSession(
                        session_id="s1",
                        title="t" * 1_100_000,
                        state="idle",
                        source="persisted",
                        freshness="synced",
                    )
                ),
            ),
            generation,
        )
        with (
            mock.patch.object(LazyActivity, "read") as lookup,
            mock.patch.object(store, "remember_activity") as remember,
        ):
            async with testing.ASGIConductor(create_app(store)) as conductor:
                known = await conductor.simulate_get("/api/v1/sessions/s1/activity")
                fallback = await conductor.simulate_get(
                    "/api/v1/sessions/s1/activity?includeKnown=true"
                )
                missing = await conductor.simulate_get(
                    "/api/v1/sessions/absent/activity"
                )
            remember.assert_not_called()
        assert known.status_code == 200, "A known session is queryable."
        assert fallback.status_code == 200, "Known evidence can be requested."
        assert known.json["session"] is None, "Known activity needs no enrichment."
        assert fallback.json["session"]["state"] == "idle", (
            "The explicit fallback must return current known evidence without Lody."
        )
        assert len(fallback.json["session"]["title"]) == 1_100_000, (
            "A known session too large for a batch frame must retain its title."
        )
        assert missing.status_code == 404, "Unknown identities must not reach Lody."
        lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_activity_rejected_at_the_sidecar_is_stale(tmp_path: Path) -> None:
    """A second fence can reject evidence after a successful provider call."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        session = observed_session(state="unknown", source="metadata")
        await store.ingest(
            envelope(1, options=EventOptions(session=session)), generation
        )
        activity = mock.AsyncMock(return_value=observed_session())
        reads = legacy_reads(store, ReadCapabilities(activity=activity))
        with mock.patch.object(store, "remember_activity", return_value=None) as write:
            outcome = await activity_resolver(
                store, reads
            ).resolve_and_remember_activity("s1")
        activity.assert_awaited_once()
        write.assert_awaited_once()
        assert outcome.status == ReadStatus.STALE, "The commit fence wins."
        assert outcome.projection is None, "Discard a superseded observation."


@pytest.mark.asyncio
async def test_activity_cache_miss_defers_observation_without_saving(
    tmp_path: Path,
) -> None:
    """A stored query defers live work and an explicit observation is still unsaved."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1"])
        baseline = await store.snapshot()
        previous = await store.session_projection("s1")
        assert previous is not None, "Start from an unknown session."
        pending = captured_projection(previous)
        read = mock.AsyncMock(return_value=observed_session())
        reads = legacy_reads(store, ReadCapabilities(activity=read))
        with mock.patch.object(store, "remember_activity") as remember:
            with mock.patch.object(
                SessionReads,
                "activity_result",
                side_effect=AssertionError("A stored query must not call a provider."),
            ) as live:
                deferred = await activity_resolver(store, reads).query("s1")
                live.assert_not_called()
            assert deferred == ActivityResolution(projection=None, pending=pending), (
                "Keep the exact projection for a later observation."
            )
            read.assert_not_awaited()
            result = await activity_resolver(store, reads).observe_activity(
                "s1", pending
            )
            remember.assert_not_called()
        read.assert_awaited_once()
        assert result.status == ReadStatus.AVAILABLE, "A live result was returned."
        assert result.projection is not None, "Return a projection."
        assert result.projection.facts.session_id == "s1", (
            "Preserve the public identity."
        )
        assert result.projection.facts.state == "running", "Return fresh activity."
        assert await store.snapshot() == baseline, "Keep the journal unchanged."
        assert await store.restore_activity([previous]) == [previous], (
            "No sidecar write."
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["single", "batch"])
async def test_activity_routes_save_fresh_evidence_once(
    tmp_path: Path, route: str
) -> None:
    """Both routes query fresh evidence once and reuse the resulting sidecar hit."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1"])
        with (
            mock.patch.object(
                LazyActivity, "read", return_value=observed_session()
            ) as read,
            mock.patch.object(
                store, "remember_activity", wraps=store.remember_activity
            ) as remember,
            mock.patch.object(
                activity_resolution,
                "query_activity",
                wraps=activity_resolution.query_activity,
            ) as query,
        ):
            async with testing.ASGIConductor(create_app(store)) as conductor:
                for _ in range(2):
                    if route == "single":
                        response = await conductor.simulate_get(
                            "/api/v1/sessions/s1/activity"
                        )
                    else:
                        response = await conductor.simulate_post(
                            "/api/v1/sessions/activity", json={"sessionIds": ["s1"]}
                        )
                    assert response.status_code == 200, "Both requests must succeed."
                    remember.assert_awaited_once()
            read.assert_awaited_once()
            expected = 2 if route == "single" else 1
            assert query.await_count == expected, "Batch cache hits skip resolution."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", ["session_projection", "restore_activity", "remember_activity"]
)
@pytest.mark.parametrize(
    "route", ["/sessions/private-id/activity", "/session-activity?sessionId=private-id"]
)
async def test_single_activity_storage_fault(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, operation: str, route: str
) -> None:
    """Both aliases redact storage faults and stop before any subsequent work."""
    error = OperationalError("private-sql", {}, RuntimeError("private-detail"))
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["private-id"])
        baseline = await store.snapshot()
        save_activity = store.remember_activity
        with (
            counted_reads("session_activity.http_503"),
            mock.patch.object(
                LazyActivity,
                "read",
                return_value=ObservedSession(
                    "private-id",
                    state="running",
                    source="persisted",
                    freshness="synced",
                ),
            ) as read,
            mock.patch.object(store, "remember_activity", wraps=save_activity) as save,
            mock.patch.object(store, operation, side_effect=error) as failure,
        ):
            async with testing.ASGIConductor(create_app(store)) as conductor:
                response = await conductor.simulate_get("/api/v1" + route)
                after = await store.snapshot()
            failure.assert_awaited_once()
            if operation != "remember_activity":
                read.assert_not_awaited()
                save.assert_not_awaited()
        assert after == baseline, "Leave durable activity untouched."
    assert response.status_code == 503, "Distinguish storage failure from absence."
    assert response.json == {
        "title": "503 Service Unavailable",
        "description": "Session activity storage is unavailable.",
    }, "Return only the fixed response."
    warning = (
        "operation=session_activity category=storage error=OperationalError "
        f"workspace_tag={identity_tag('w1')} session_tag={identity_tag('private-id')}"
    )
    assert_warning_contract(
        caplog,
        [("ishiban.session_reads", warning)],
        secrets=("private-id", "private-sql", "private-detail"),
    )
