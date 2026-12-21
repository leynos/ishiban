"""Collector recovery preserves health history without fabricating session outcomes."""

import asyncio
import dataclasses as dc
import functools
import typing as typ
from unittest import mock

import pytest
from collector_support import collector_for_store
from diagnostic_assertions import assert_warning_contract
from lody_process_support import controlled_observer_lines
from storage_support import as_events, as_snapshot, observer_frame, opened_store
from test_commands_adapter import _failing_at_exit
from test_live_background_regressions import _recent_session

from ishiban import collector as observation
from ishiban import lody_observer, lody_source
from ishiban.background_state import BackgroundTaskLookup
from ishiban.collector import Collector, CollectorOptions
from ishiban.observation import DiscoveredSession
from ishiban.observer_backoff import ObserverBackoff
from ishiban.protocol import Catalogue, ProtocolError
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "source_error", "expected_summary"),
    [
        (
            CollectorOptions(github=False),
            ProtocolError("Wrong workspace"),
            "Wrong workspace",
        ),
        (
            CollectorOptions(github=False),
            OSError("private transport details"),
            "Lody source failure (OSError); reconnecting.",
        ),
        (
            CollectorOptions(github=False, source_ports=mock.Mock()),
            OSError("private transport details"),
            "Source failure (OSError). Reconnecting.",
        ),
    ],
    ids=["protocol-diagnostic", "sanitized-transport-error", "injected-primary"],
)
async def test_collector_retries_preserve_errors_and_release_on_cancellation(
    tmp_path: Path,
    options: CollectorOptions,
    source_error: Exception,
    expected_summary: str,
) -> None:
    """Retries journal their source failures and cancellation records stopped health."""
    delays: list[float] = []

    async def two_attempts(delay: float) -> None:
        """Advance one backoff and cancel the next without delaying the test.

        Raises
        ------
        asyncio.CancelledError
            After two source attempts have reached their backoff boundary.
        """
        delays.append(delay)
        if len(delays) > 1:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    source = mock.AsyncMock(side_effect=source_error)
    async with opened_store(tmp_path) as store:
        worker = Collector.primary(
            store, "leynos", dc.replace(options, sleep=two_attempts)
        )
        with (
            mock.patch.object(worker, "_follow", source),
            pytest.raises(asyncio.CancelledError),
        ):
            await worker.run()
        snapshot = as_snapshot(await store.snapshot())
        failures = [
            event["projection"]
            for event in as_events(await store.events(0))
            if event["projection"].get("state") == "disconnected"
        ]
        assert source.await_count == 2, (
            "The collector must reconnect after source loss."
        )
        assert delays[0] < delays[1], (
            "Reconnect backoff must increase between attempts."
        )
        assert [failure.get("lastError") for failure in failures] == [
            expected_summary
        ] * 2, (
            "Health history must preserve safe diagnostics for every failed generation."
        )
        assert snapshot["collector"]["state"] == "stopped", (
            "Cancelling reconnect must close collector ownership explicitly."
        )
        assert snapshot["sessions"] == [], "Source failure cannot manufacture sessions."


@pytest.mark.asyncio
@pytest.mark.parametrize("source_error", [None, OSError("temporarily unavailable")])
async def test_periodic_refresh_preserves_collector_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source_error: OSError | None
) -> None:
    """A refresh reports stale associations without stopping observation."""
    original_sleep = asyncio.sleep
    waits: list[float] = []

    async def one_refresh(delay: float) -> None:
        """Run exactly one catalogue tick while preserving unrelated async yields.

        Raises
        ------
        asyncio.CancelledError
            After the first refresh has completed.
        """
        if delay != 300:
            await original_sleep(delay)
            return
        waits.append(delay)
        if len(waits) > 1:
            raise asyncio.CancelledError
        await original_sleep(0)

    source = mock.AsyncMock(
        return_value=Catalogue(ok=True, workspace_id="w1", sessions=[]),
        side_effect=source_error,
    )
    monkeypatch.setattr(lody_source, "read_catalogue", source)
    monkeypatch.setattr(observation.asyncio, "sleep", one_refresh)
    async with opened_store(tmp_path) as store:
        collector = await collector_for_store(store)
        with pytest.raises(asyncio.CancelledError):
            await collector._refresh()
        health = as_snapshot(await store.snapshot())["collector"]
        source.assert_awaited_once_with("leynos", "lody")
        assert health["state"] == "following", (
            "Refresh failure cannot imply observer loss."
        )
        assert (health.get("lastError") is not None) == (source_error is not None), (
            "Failed refreshes alone mark associations as potentially stale."
        )


@pytest.mark.asyncio
async def test_refresh_uses_injected_sleep_for_retry_pacing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refresh publishes health, then awaits the injected retry sleep."""
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        """Record one retry delay and cancel after the second.

        Raises
        ------
        asyncio.CancelledError
            After two retry delays have been observed.
        """
        delays.append(delay)
        await asyncio.sleep(0)
        if len(delays) == 2:
            raise asyncio.CancelledError

    async with opened_store(tmp_path) as store:
        collector = Collector.primary(
            store, "leynos", options=CollectorOptions(sleep=fake_sleep)
        )

        async def failing_refresh(
            _catalogue: Catalogue | None = None, *, health: object = None
        ) -> None:
            """Fail one catalogue refresh.

            Raises
            ------
            StorageUnavailableError
                Always, to exercise the retry path.
            """
            _, _ = _catalogue, health
            await asyncio.sleep(0)
            raise StorageUnavailableError

        monkeypatch.setattr(collector, "_refresh_once", failing_refresh)

        with pytest.raises(asyncio.CancelledError):
            await collector._refresh(start_immediately=True)

    assert delays == [1.0, 2.0], (
        "Refresh must use the injected sleep with capped doubling delays."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 2])
async def test_partial_publication_reports_one_bounded_summary(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, count: int
) -> None:
    """Report incomplete discovery once, including an empty page."""
    sessions = [DiscoveredSession(id=f"private-{index}") for index in range(count)]
    async with opened_store(tmp_path) as store:
        worker = await collector_for_store(store)
        await worker.reconcile(
            Catalogue(workspace_id="w1", sessions=sessions, complete=False)
        )
    warning = (
        f"operation=catalogue.publish_partial session_count={count} incomplete=true"
    )
    assert_warning_contract(
        caplog, [("ishiban.collector", warning)], secrets=["private"]
    )


@pytest.mark.asyncio
async def test_empty_partial_page_preserves_sweep_members_and_revisions(
    tmp_path: Path,
) -> None:
    """No reported rows means no writes or invalidated in-flight reads."""
    async with opened_store(tmp_path) as store:
        collector = await collector_for_store(store)
        session = _recent_session("known", 2_000_000_000_000)
        await collector.reconcile(Catalogue(workspace_id="w1", sessions=[session]))
        live = collector.live_background
        stale = collector.stale_active
        (candidate,) = live._candidates
        (row,) = stale._catalogue_sessions
        assert candidate.session_id == row.session_id == "known", "Seed both sweeps."
        live_revision = live.catalogue_revision
        stale_revision = stale.catalogue_revision
        cursor = await store.current_cursor()

        await collector.reconcile(
            Catalogue(workspace_id="w1", sessions=[], complete=False)
        )

        assert live._candidates == (candidate,), "Retain the native sweep candidate."
        assert stale._catalogue_sessions == (row,), "Retain the stale-active row."
        assert live.catalogue_revision == live_revision, "Keep native reads valid."
        assert stale.catalogue_revision == stale_revision, "Keep stale reads valid."
        assert not await store.events(cursor), "Do not write a catalogue entry."


@pytest.mark.asyncio
async def test_default_reader_requires_a_complete_nonempty_catalogue(
    tmp_path: Path,
) -> None:
    """Only a complete membership list can scope a background task lookup."""
    background = mock.AsyncMock(return_value=BackgroundTaskLookup())
    options = CollectorOptions(github=False, background_reader=background)
    sessions = [DiscoveredSession(id="known")]
    async with opened_store(tmp_path) as store:
        collector = Collector.primary(store, "selector", options=options)
        collector.generation = await store.begin_generation()
        await collector._refresh_once(
            Catalogue(workspace_id="w1", sessions=sessions, complete=False)
        )
        background.assert_not_awaited()
        await collector._refresh_once(Catalogue(workspace_id="w1", sessions=[]))
        background.assert_not_awaited()
        await collector._refresh_once(Catalogue(workspace_id="w1", sessions=sessions))
        background.assert_awaited_once_with(
            "selector",
            "lody",
            schedule_scan=mock.ANY,
            known_session_ids=frozenset({"known"}),
        )


@pytest.mark.asyncio
async def test_live_stream_failure_uses_fixed_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A late transport failure with no source diagnostic gets a fixed summary."""
    monkeypatch.setattr(lody_observer, "live_bytes", _failing_at_exit)
    async with opened_store(tmp_path) as store:
        worker = Collector.primary(
            store, "selector", options=CollectorOptions(github=False)
        )
        worker.generation = await store.begin_generation()
        await asyncio.wait_for(
            worker._observe_generation(None, ObserverBackoff()), timeout=3
        )
        health = as_snapshot(await store.snapshot())["collector"]
        assert health["state"] == "disconnected", "Signal loss of the observer."
        assert health["lastError"] == "Observer stream failed.", (
            "Never persist transport text."
        )


@pytest.mark.asyncio
async def test_versioned_snapshot_ingests_without_diagnostic_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ordinary session snapshot writes evidence without a diagnostic report."""
    stdout = asyncio.StreamReader()
    # Stop before ready so the catalogue refresh cannot write its own health.
    stdout.feed_data(observer_frame("lody-observer.jsonl").splitlines(keepends=True)[0])
    stdout.feed_eof()
    monkeypatch.setattr(
        lody_source,
        "observer_lines",
        functools.partial(controlled_observer_lines, stdout=stdout),
    )
    async with opened_store(tmp_path) as store:
        collector = await collector_for_store(store)
        with (
            mock.patch.object(store, "health", wraps=store.health) as health,
            pytest.raises(ProtocolError, match="Observer exited"),
        ):
            await collector._follow()
        health.assert_not_called()
        assert await store.session_projection("session"), "Ingest the versioned record."
