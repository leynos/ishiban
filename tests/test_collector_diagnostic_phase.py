"""A diagnostic's health state follows the collector's lifecycle phase.

The once-a-minute recorder never chooses a state. It reports the one its
caller names, and the collector derives that from the phase it is in: before
``ready`` it is ``connecting``, between ``ready`` and the first reconciliation
it is ``catalogue_ready``, and only afterwards is it ``following``. These
tests drive the real collector over a controlled stream and read persisted
health, so a recorder that ignored the phase, or a collector that passed a
constant, would fail here.
"""

import asyncio
import contextlib
import functools
import json
import sqlite3
import typing as typ
from unittest import mock

import pytest
import storage_support
from lody_process_support import controlled_observer_lines
from sqlalchemy.exc import OperationalError

from ishiban import collector as observation
from ishiban import lody_source
from ishiban.collector import CollectorOptions
from ishiban.collector_health import SourceHealth
from ishiban.observation import CataloguePage as Catalogue
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.observation import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban import source_health
    from ishiban.observation_journal import SourceLifecycle
    from ishiban.storage import Store
    from tests.storage_contracts import Snapshot

RATE_LIMITED = json.dumps({
    "type": "error",
    "error": 'Streams sync failed: server_error ({"status":429})',
})
HEADLINE = "Lody observer error: Streams sync failed: server_error (HTTP 429)"


def _diagnostic() -> bytes:
    """Return one unversioned Lody diagnostic line.

    Returns
    -------
    bytes
        The diagnostic as the observer stream would frame it. It carries no
        workspace identity, so it is valid in every fixture workspace.
    """
    return RATE_LIMITED.encode() + b"\n"


def _install(monkeypatch: pytest.MonkeyPatch, stdout: asyncio.StreamReader) -> None:
    """Patch the collector's observer source with a controlled stream."""
    monkeypatch.setattr(
        lody_source,
        "observer_lines",
        functools.partial(controlled_observer_lines, stdout=stdout),
    )


async def _collector(store: Store) -> observation.Collector:
    """Return a GitHub-disabled collector bound to ``store``'s next generation.

    Returns
    -------
    observation.Collector
        A collector whose generation matches the store.
    """
    collector = observation.Collector.primary(
        store, "leynos", options=CollectorOptions(github=False)
    )
    collector.generation = await store.begin_generation()
    return collector


async def _wait_for_health_state(store: Store, state: str) -> Snapshot:
    """Wait until persisted collector health reports ``state``.

    Returns
    -------
    Snapshot
        The first snapshot whose collector state matches.
    """
    async with asyncio.timeout(2):
        while True:
            snapshot = storage_support.as_snapshot(await store.snapshot())
            if snapshot["collector"]["state"] == state:
                return snapshot
            await asyncio.sleep(0.01)


async def _wait_for_headline(store: Store, state: str) -> Snapshot:
    """Wait until a diagnostic headline is persisted in the given state.

    Returns
    -------
    Snapshot
        The first snapshot whose state matches and whose ``lastError`` is the
        diagnostic headline.
    """
    async with asyncio.timeout(2):
        while True:
            snapshot = storage_support.as_snapshot(await store.snapshot())
            if (
                snapshot["collector"]["state"] == state
                and snapshot["collector"]["lastError"] == HEADLINE
            ):
                return snapshot
            await asyncio.sleep(0.01)


async def _teardown(stdout: asyncio.StreamReader, follow: asyncio.Task[None]) -> None:
    """End the controlled stream and await the observer's erroring exit.

    The observer always ends in an error; a bare EOF is a ``ProtocolError``
    naming the stream end, so the task's exception type is what is asserted
    rather than any particular message.
    """
    stdout.feed_eof()
    with pytest.raises(ProtocolError):
        await follow


@contextlib.asynccontextmanager
async def _following(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    stdout: asyncio.StreamReader,
    catalogue: Catalogue | None = None,
) -> cabc.AsyncIterator[Store]:
    """Run one collector's observer over ``stdout`` and yield its store.

    ``catalogue`` is the initial snapshot an immediate first refresh reports.
    The observer is reaped and its expected protocol error consumed on exit.

    Yields
    ------
    Store
        The store the collector observes into.
    """
    _install(monkeypatch, stdout)
    async with storage_support.opened_store(tmp_path) as store:
        follow = asyncio.create_task((await _collector(store))._follow(catalogue))
        try:
            yield store
        finally:
            await _teardown(stdout, follow)


def _ready_with_background(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[asyncio.StreamReader, Catalogue]:
    """Return a ready stream and a one-session catalogue for a refresh.

    The background reader is stubbed so reconciliation needs no extra command.

    Returns
    -------
    tuple of asyncio.StreamReader and Catalogue
        The pre-fed ready stream and the catalogue a first refresh publishes.
    """
    stdout = asyncio.StreamReader()
    stdout.feed_data(storage_support.observer_frame("lody-observer.jsonl"))
    monkeypatch.setattr(
        observation, "read_background_tasks", mock.AsyncMock(return_value=None)
    )
    catalogue = Catalogue(
        ok=True,
        workspace_id="w1",
        sessions=[RawSession(id="session", title="t", repo_full_name="leynos/f")],
    )
    return stdout, catalogue


@pytest.mark.asyncio
async def test_diagnostic_before_ready_reports_connecting(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A diagnostic ahead of ``ready`` keeps the pre-ready connecting phase.

    No refresh task exists yet, so this is the deterministic place to assert
    the diagnostic's headline reaches health: nothing can race the write or
    discard it as stale.
    """
    stdout = asyncio.StreamReader()
    stdout.feed_data(_diagnostic())
    async with _following(tmp_path, monkeypatch, stdout) as store:
        snapshot = await _wait_for_headline(store, "connecting")
        assert snapshot["collector"]["state"] == "connecting", (
            "Before ready, a diagnostic must not claim a later phase."
        )
        assert snapshot["collector"]["lastError"] == HEADLINE, (
            "The diagnostic headline is the latest source error."
        )


@pytest.mark.asyncio
async def test_diagnostic_after_ready_reports_catalogue_ready_not_following(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A diagnostic between ready and reconciliation stays in the quiet phase."""
    stdout = asyncio.StreamReader()
    stdout.feed_data(storage_support.observer_frame("lody-observer.jsonl"))
    stdout.feed_data(_diagnostic())
    blocker = asyncio.Event()

    async def held_refresh(*_args: object, **_kwargs: object) -> None:
        """Keep the generation in its quiet phase until teardown."""
        await blocker.wait()

    _install(monkeypatch, stdout)
    async with storage_support.opened_store(tmp_path) as store:
        collector = await _collector(store)
        # Hold the refresh task so the quiet phase cannot end during the test.
        monkeypatch.setattr(collector, "_refresh", held_refresh)
        follow = asyncio.create_task(collector._follow())
        try:
            snapshot = await _wait_for_headline(store, "catalogue_ready")
            assert snapshot["collector"]["state"] == "catalogue_ready", (
                "A diagnostic must not promote following before reconciliation."
            )
        finally:
            blocker.set()
            await _teardown(stdout, follow)


@pytest.mark.asyncio
async def test_diagnostic_after_reconciliation_reports_following(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A diagnostic after the first reconciliation reports following."""
    stdout, catalogue = _ready_with_background(monkeypatch)
    # The store reports ``following`` just before the collector changes phase. A
    # diagnostic sent between the two is correctly discarded as stale.
    promoted = asyncio.Event()
    promote = SourceHealth.promote

    def signal_promotion(health: SourceHealth) -> None:
        """Change phase, then release the test."""
        promote(health)
        promoted.set()

    monkeypatch.setattr(SourceHealth, "promote", signal_promotion)
    async with _following(tmp_path, monkeypatch, stdout, catalogue) as store:
        await asyncio.wait_for(promoted.wait(), timeout=2)
        stdout.feed_data(_diagnostic())
        snapshot = await _wait_for_headline(store, "following")
        assert snapshot["collector"]["state"] == "following", (
            "After reconciliation the diagnostic keeps the live phase."
        )


@pytest.mark.asyncio
async def test_a_diagnostic_between_the_write_and_the_promotion_is_kept(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store already reports following while the collector does not (#185)."""
    stdout, catalogue = _ready_with_background(monkeypatch)
    stored, resume = asyncio.Event(), asyncio.Event()
    publish = observation.publish_health

    async def publish_then_pause(
        lifecycle: SourceLifecycle, generation: int, report: source_health.HealthReport
    ) -> None:
        """Hold the collector between the stored phase and its own."""
        await publish(lifecycle, generation, report)
        stored.set()
        await resume.wait()

    monkeypatch.setattr(observation, "publish_health", publish_then_pause)
    async with _following(tmp_path, monkeypatch, stdout, catalogue) as store:
        await asyncio.wait_for(stored.wait(), timeout=2)
        stdout.feed_data(_diagnostic())
        try:
            snapshot = await _wait_for_headline(store, "following")
        finally:
            resume.set()
    assert snapshot["collector"]["state"] == "following", "Keep the later phase."


@pytest.mark.asyncio
async def test_failed_initial_health_write_keeps_the_quiet_phase(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A diagnostics during a failed initial health write stays catalogue_ready.

    The completed refresh publishes ``following`` only after its health write
    succeeds. If that write fails, the quiet phase must persist through the
    retry, so a diagnostic arriving then cannot promote ``following`` early.
    """
    stdout, catalogue = _ready_with_background(monkeypatch)
    async with storage_support.opened_store(tmp_path) as store:
        original_health = store.health
        failures_remaining = 1
        hold_retry = asyncio.Event()
        retry_held = asyncio.Event()

        async def faulty_health(
            state: source_health.HealthState, generation: int, error: str | None = None
        ) -> source_health.HealthWrite:
            """Fail the first follow-health write once, then behave normally.

            Returns
            -------
            HealthWrite
                The real outcome after the injected fault is consumed.

            Raises
            ------
            OperationalError
                On the first ``following`` write only.
            """
            nonlocal failures_remaining
            if state == "following" and failures_remaining:
                failures_remaining -= 1
                raise OperationalError("health", {}, sqlite3.OperationalError())
            return await original_health(state, generation, error)

        async def held_sleep(delay: float) -> None:
            """Hold the retry wait so a diagnostic can arrive during it."""
            if delay == 300:
                await asyncio.Event().wait()
                return
            retry_held.set()
            await hold_retry.wait()

        _install(monkeypatch, stdout)
        monkeypatch.setattr(store, "health", faulty_health)
        collector = observation.Collector.primary(
            store,
            "leynos",
            options=CollectorOptions(github=False, sleep=held_sleep),
        )
        collector.generation = await store.begin_generation()
        follow = asyncio.create_task(collector._follow(catalogue))
        try:
            # Wait for the failed follow-health write to reach its retry, which
            # proves the initial write failed and the quiet phase persisted.
            await asyncio.wait_for(retry_held.wait(), timeout=2)
            held = storage_support.as_snapshot(await store.snapshot())
            assert held["collector"]["state"] == "catalogue_ready", (
                "A failed follow-health write must leave the quiet phase."
            )
            stdout.feed_data(_diagnostic())
            snapshot = await _wait_for_headline(store, "catalogue_ready")
            assert snapshot["collector"]["state"] == "catalogue_ready", (
                "A diagnostic during a failed initial health write must not "
                "promote following before the phase has ended."
            )
        finally:
            hold_retry.set()
            await _teardown(stdout, follow)
