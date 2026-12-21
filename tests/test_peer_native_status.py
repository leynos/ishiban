"""Verify peer-native membership against independent catalogue and probe writes."""

import typing as typ
from unittest import mock

import msgspec
import pytest
from diagnostic_assertions import drain
from storage_support import EventOptions, envelope, opened_store, rejected_source
from test_collector_enrichment import _catalogue_entry

from ishiban.background_state import BackgroundTaskLookup
from ishiban.collector import Collector, CollectorOptions
from ishiban.domain import NativeUpdate
from ishiban.observation import CataloguePage
from ishiban.session_reads import (
    ReadCapabilities,
    ReadStatus,
    UpstreamSessionMissingError,
)
from ishiban.session_registry import ExternalSessionRef
from ishiban.storage.background_sources import stored_background_sources
from ishiban.storage.projection_evidence import execution_basis
from ishiban.storage.source_fence import SourceRejection, SourceRejections

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store

_NATIVE = "native_background"
_PAGE = CataloguePage(workspace_id="w1", sessions=[])
_EMPTY = BackgroundTaskLookup(automation_available=True, schedule_available=True)


async def _collector(store: Store, probe: mock.AsyncMock | None) -> Collector:
    """Hydrate once before a peer appears or a restored source changes.

    Returns
    -------
    Collector
        A worker whose primary lookups never report peer sources.
    """
    options = CollectorOptions(
        github=False,
        provider_readers={("peer", "remote"): ReadCapabilities(background=probe)},
    )
    worker = Collector.primary(store, "workspace", options=options)
    worker.generation = await store.begin_generation()
    worker.background_tasks.hydrate_from_sources(
        stored_background_sources(await store.snapshot())
    )
    return worker


async def _publish(store: Store, sources: list[str], *, recent: bool = True) -> str:
    """Bind a peer and publish its current metadata.

    Returns
    -------
    str
        The public ID used by the scheduler.
    """
    journal = store.journal("peer", upstream_workspace="remote")
    generation = await journal.current_generation() or await journal.begin_generation()
    ids = await store.registry.bind(ExternalSessionRef("peer", "remote", "s1"))
    entry = msgspec.structs.replace(
        _catalogue_entry(ids.session_id),
        last_message_at=2_000_000_000_000 if recent else 1,
        has_background_task=bool(sources),
        background_task_sources=sources,
    )
    await journal.catalogue(entry, generation)
    return ids.session_id


async def _sweep(worker: Collector) -> int:
    """Keep primary probes out of peer-only sweeps.

    Returns
    -------
    int
        The number of changed projections.
    """
    legacy = mock.AsyncMock()
    changed = await worker.live_background.sweep_once(legacy, read_status=legacy)
    legacy.assert_not_awaited()
    return changed


async def _assert_sources(store: Store, public: str, expected: list[str]) -> None:
    """Check the summary and all retained contributions together."""
    row = await store.session_projection(public)
    assert row, "Keep the peer projection."
    assert row["backgroundTaskSources"] == expected, "Preserve independent sources."
    assert row["hasBackgroundTask"] is bool(expected), "Keep the badge consistent."
    event = (await store.events(0))[-1]
    assert event["eventType"] == "background.changed", "Emit the status change."
    assert event["source"] == "session.status", "Identify a peer-native change."
    assert event["projection"] == row, "Replay the merged projection."


@pytest.mark.asyncio
@pytest.mark.parametrize("sources", [["schedule"], ["automation", "schedule"]])
async def test_peer_native_changes_preserve_current_sources(
    tmp_path: Path, sources: list[str]
) -> None:
    """A probe must use metadata committed even after candidate selection."""
    async with opened_store(tmp_path) as store:
        probe = mock.AsyncMock(side_effect=[True, True, False, False])
        worker = await _collector(store, probe)
        public = await _publish(store, ["automation"])
        await worker.reconcile(_PAGE, background_tasks=_EMPTY)
        await _publish(store, sources)
        for active in (True, False):
            assert await _sweep(worker) == 1, "Publish one membership change."
            expected = [*sources, _NATIVE] if active else sources
            await _assert_sources(store, public, expected)
            before = await store.snapshot()
            assert await _sweep(worker) == 0, "Do not count an unchanged result."
            assert await store.snapshot() == before, "Duplicate reads must be quiet."
        assert probe.await_count == 4, "Exercise both repeated outcomes."


@pytest.mark.asyncio
@pytest.mark.parametrize("recent", [True, False])
async def test_late_peer_retained_native_is_probed_and_cleared(
    tmp_path: Path, *, recent: bool
) -> None:
    """Retained membership makes even an old peer eligible after hydration."""
    async with opened_store(tmp_path) as store:
        worker = await _collector(store, mock.AsyncMock(return_value=False))
        public = await _publish(store, ["schedule", _NATIVE], recent=recent)
        await worker.reconcile(_PAGE, background_tasks=_EMPTY)
        assert await _sweep(worker) == 1, "Clear retained peer activity."
        await _assert_sources(store, public, ["schedule"])
        assert public not in worker.background_tasks.native_background_sessions, (
            "Discard cleared membership."
        )


@pytest.mark.asyncio
async def test_restart_and_removal_fence_peer_native_results(tmp_path: Path) -> None:
    """A restarted probe can clear native work without erasing a schedule."""
    async with opened_store(tmp_path) as store:
        public = await _publish(store, ["schedule", _NATIVE])
    async with opened_store(tmp_path) as reopened:
        probe = mock.AsyncMock(side_effect=[False, True])
        worker = await _collector(reopened, probe)
        await worker.reconcile(_PAGE, background_tasks=_EMPTY)
        assert await _sweep(worker) == 1, "Accept the first negative after restart."
        await _assert_sources(reopened, public, ["schedule"])
        journal = reopened.journal("peer", upstream_workspace="remote")
        generation = await journal.current_generation()
        assert generation is not None, "Retain the generation."
        removed = envelope(1, options=EventOptions(event_type="session.removed"))
        await journal.ingest(
            msgspec.structs.replace(removed, workspace_id="remote"), generation
        )
        before = await reopened.snapshot()
        assert await _sweep(worker) == 0, "Skip a removed candidate."
        assert await reopened.snapshot() == before, "Never revive a removed peer."
        probe.assert_awaited_once()


@pytest.mark.asyncio
async def test_native_negative_merges_a_concurrent_peer_catalogue(
    tmp_path: Path,
) -> None:
    """A peer can publish retained native work after the probe has started."""
    async with opened_store(tmp_path) as store:

        async def publish_before_reply(_key: str, _revision: int) -> bool:
            """Add a schedule and native work under a newer metadata revision.

            Returns
            -------
            bool
                A negative status even though the tracker already says inactive.
            """
            await _publish(store, ["schedule", _NATIVE])
            return False

        worker = await _collector(
            store, mock.AsyncMock(side_effect=publish_before_reply)
        )
        public = await _publish(store, ["automation"])
        await worker.reconcile(_PAGE)
        assert await _sweep(worker) == 1, "The current peer row needs a correction."
        await _assert_sources(store, public, ["schedule"])
        other = store.journal("other", upstream_workspace="remote")
        result = await other.native_provenance(
            NativeUpdate(
                _catalogue_entry(public),
                execution_basis(await store.session_projection(public)),
            ),
            await other.begin_generation(),
        )
        assert result is None, "An unrelated peer cannot write this projection."


@pytest.mark.asyncio
async def test_peer_fence_counts_only_publication_commands(tmp_path: Path) -> None:
    """A foreign generation query cannot inflate counts for rejected writes."""
    reports: list[SourceRejection] = []
    async with opened_store(tmp_path) as store:
        generation = await store.journal("peer").begin_generation()
        foreign = store.journal(
            "peer",
            upstream_workspace="other",
            rejections=SourceRejections(reports.append),
        )
        entry = _catalogue_entry("child")
        with rejected_source("foreign_workspace"):
            await foreign.current_generation()
        assert not reports, "Generation queries are silent."
        with rejected_source("foreign_workspace"):
            await foreign.catalogue(entry, generation)
        with rejected_source("foreign_workspace"):
            await foreign.native_provenance(NativeUpdate(entry, None), generation)
    assert [(r.operation, r.rejected) for r in reports] == [
        ("publish", 1),
        ("native_provenance", 2),
    ], "Count each rejected command exactly once."


@pytest.mark.asyncio
async def test_refresh_observes_native_commit_before_publication(
    tmp_path: Path,
) -> None:
    """A probe committing just before publication keeps an old peer eligible."""
    async with opened_store(tmp_path) as store:
        probe = mock.AsyncMock(side_effect=[True, False])
        worker = await _collector(store, probe)
        public = await _publish(store, ["schedule"])
        await worker.reconcile(_PAGE)
        sweeper = worker.live_background

        async def activate(*_args: object, **_kwargs: object) -> object:
            """Commit a native activation at the publication boundary.

            Returns
            -------
            object
                The mock sentinel delegates to the original publication method.
            """
            assert await _sweep(worker) == 1, (
                "Commit activation before taking the lock."
            )
            await _assert_sources(store, public, ["schedule", _NATIVE])
            return mock.DEFAULT

        with mock.patch.object(
            sweeper,
            "publish_catalogue",
            wraps=sweeper.publish_catalogue,
            side_effect=activate,
        ):
            await worker.reconcile(_PAGE)
        assert public in worker.background_tasks.native_background_sessions, (
            "Publishing peer metadata must retain the committed activation."
        )
        with mock.patch.object(sweeper, "clock_ms", return_value=3_000_000_000_000):
            assert await _sweep(worker) == 1, (
                "Probe active peers after recency expires."
            )
        await _assert_sources(store, public, ["schedule"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [
        ReadStatus.UNSUPPORTED,
        ReadStatus.MISSING,
        ReadStatus.STALE,
        ReadStatus.UNAVAILABLE,
    ],
)
async def test_peer_probe_records_only_outages(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, status: ReadStatus
) -> None:
    """Missing, unsupported or superseded probes cannot inflate outage counts."""
    async with opened_store(tmp_path) as store:

        async def read(_key: str, _revision: int) -> bool | None:
            """Drive the owner reader through each no-value result.

            Returns
            -------
            bool or None
                A superseded negative or an unavailable response.

            Raises
            ------
            UpstreamSessionMissingError
                If the adapter confirms the peer has removed the session.
            """
            if status == ReadStatus.MISSING:
                raise UpstreamSessionMissingError
            if status == ReadStatus.STALE:
                await store.journal(
                    "peer", upstream_workspace="remote"
                ).begin_generation()
                return False
            return None

        probe = (
            None
            if status == ReadStatus.UNSUPPORTED
            else mock.AsyncMock(side_effect=read)
        )
        worker = await _collector(store, probe)
        public = await _publish(store, [_NATIVE])
        await worker.reconcile(_PAGE)
        assert await _sweep(worker) == 0, "A no-value outcome cannot alter membership."
        assert public in worker.background_tasks.native_background_sessions, (
            "Retain the last confirmed peer status."
        )
        if probe is not None:
            probe.assert_awaited_once()
    drain()
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.live_background_probe"
    ]
    outage = "Native background sweep probes unavailable category=unavailable count=1"
    assert warnings == ([outage] if status == ReadStatus.UNAVAILABLE else []), (
        "Only an actual provider outage contributes to the aggregate."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "category"), [(OSError, "cli"), (msgspec.DecodeError, "protocol")]
)
async def test_peer_probe_preserves_failure_category(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
    category: str,
) -> None:
    """Count a peer failure under the same category as a primary probe failure."""
    async with opened_store(tmp_path) as store:
        worker = await _collector(store, mock.AsyncMock(side_effect=error("private")))
        await _publish(store, [_NATIVE])
        await worker.reconcile(_PAGE)
        assert await _sweep(worker) == 0, "A failed probe cannot change membership."
    drain()
    assert [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.live_background_probe"
    ] == [f"Native background sweep probes unavailable category={category} count=1"], (
        "Preserve the peer failure category in the aggregate."
    )
