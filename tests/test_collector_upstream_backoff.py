"""An observer that Lody ends after an error record is retried in minutes."""

import asyncio
import functools
import pathlib
import sqlite3
import sys
import typing as typ
from unittest import mock

import pytest
import storage_support
from lody_process_support import controlled_observer_lines
from sqlalchemy.exc import OperationalError
from storage_support import as_snapshot
from test_observer_backoff import _intentional_refusal

from ishiban import collector as observation
from ishiban import lody_source
from ishiban.collector import CollectorOptions
from ishiban.observation import CataloguePage, SourceDiagnostic, SourcePorts
from ishiban.observer_backoff import (
    HEALTHY_SECONDS,
    UPSTREAM_FLOOR_SECONDS,
    ObserverBackoff,
)
from ishiban.observer_diagnostics import UpstreamObserverError
from ishiban.protocol import MAX_LINE_BYTES
from ishiban.storage import Store
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import source_health as phases
    from tests.storage_contracts import Projection

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
_REFRESH_INTERVAL = 300


def _exiting_lody(directory: pathlib.Path, *, has_error: bool) -> pathlib.Path:
    """Write a fake CLI whose observer prints its stream and then exits.

    Returns
    -------
    pathlib.Path
        The executable, which mirrors Lody 0.118 after a Streams 429 when
        ``has_error`` is set.
    """
    catalogue = (FIXTURES / "lody-catalogue.json").read_text()
    events = (FIXTURES / "lody-observer.jsonl").read_text()
    if has_error:
        events += (FIXTURES / "lody-observer-error.jsonl").read_text()
    executable = directory / "fake-lody"
    executable.write_text(
        f"#!{sys.executable}\nimport sys\n"
        f"catalogue = {catalogue!r}\nevents = {events!r}\n"
        "print(catalogue if 'list' in sys.argv else events, end='', flush=True)\n"
    )
    executable.chmod(0o700)
    return executable


class _ReconnectWait:
    """Capture the first reconnect delay and hold the collector there."""

    def __init__(self) -> None:
        """Start before any reconnect."""
        self.delays: list[float] = []
        self.reached = asyncio.Event()
        self.refreshed_while_waiting = asyncio.Event()

    async def sleep(self, delay: float) -> None:
        """Hold every wait, noting the reconnect wait and later refreshes.

        A refresh-period wait that starts after the reconnect wait proves a
        whole catalogue refresh, including its health write, ran meanwhile.
        """
        if delay != _REFRESH_INTERVAL:
            self.delays.append(delay)
            self.reached.set()
        elif self.reached.is_set():
            self.refreshed_while_waiting.set()
        await asyncio.Event().wait()


async def _drive_until_reconnect(
    store: Store,
    executable: pathlib.Path,
    sleep: cabc.Callable[[float], cabc.Awaitable[None]],
    body: cabc.Callable[[], cabc.Awaitable[None]],
) -> None:
    """Run one collector to its first reconnect wait, then reap it.

    ``body`` is awaited once the wait is reached, before teardown.
    """
    collector = asyncio.create_task(
        observation.Collector.primary(
            store,
            "leynos",
            options=CollectorOptions(
                executable=str(executable),
                github=False,
                sleep=sleep,
            ),
        ).run()
    )
    try:
        async with asyncio.timeout(9):
            await body()
    finally:
        await cancel_and_reap((collector,))


async def _first_reconnect(
    tmp_path: pathlib.Path, *, has_error: bool
) -> tuple[float, dict[str, object]]:
    """Run one generation to its exit and return the wait and collector health.

    After a refusal, the health is read once a catalogue refresh has completed
    during the wait.

    Returns
    -------
    tuple of float and dict
        The first reconnect delay and the persisted collector state.
    """
    executable = _exiting_lody(tmp_path, has_error=has_error)
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'backoff.sqlite3'}", "workspace")
    await store.initialize()
    wait = _ReconnectWait()
    held: list[Projection] = []

    async def body() -> None:
        """Wait for the reconnect, then read collector health in its lifetime."""
        await wait.reached.wait()
        if has_error:
            await wait.refreshed_while_waiting.wait()
        held.append(as_snapshot(await store.snapshot())["collector"])

    try:
        await _drive_until_reconnect(store, executable, wait.sleep, body)
    finally:
        await store.close()
    return wait.delays[0], dict(held[0])


@pytest.mark.asyncio
async def test_exit_after_a_lody_error_waits_at_least_a_minute(
    tmp_path: pathlib.Path,
) -> None:
    """Lody's refusal is retried in minutes, while the catalogue is still polled."""
    delay, state = await _first_reconnect(tmp_path, has_error=True)
    assert delay >= UPSTREAM_FLOOR_SECONDS, (
        "Re-joining every room within seconds would renew the rate limit."
    )
    assert state["state"] == "disconnected", "The refused observer is not following."
    assert state["lastError"] == (
        "Lody observer error: Streams sync failed: server_error; observer exited."
    ), "A refresh during the wait must not report the observer as following."


@pytest.mark.asyncio
async def test_plain_exit_still_reconnects_quickly(tmp_path: pathlib.Path) -> None:
    """Without an error record, an exit keeps the short first retry."""
    delay, state = await _first_reconnect(tmp_path, has_error=False)
    assert delay < 3, "A plain exit keeps the one-second first retry."
    assert str(state["lastError"]).startswith("Observer exited"), (
        "A plain exit is not reported as Lody's refusal."
    )


class _StorageOutageWait:
    """Fail source-loss health once while holding the reconnect boundary."""

    def __init__(self, store: Store) -> None:
        """Bind the store whose health write will fail once."""
        self._original = store.health
        self.failed = asyncio.Event()
        self.delays: list[float] = []
        self.reached = asyncio.Event()
        # The backoff reads this clock. The fault advances it past the healthy
        # window, so a whole-generation measurement would reset the delay.
        self.now = 0.0

    async def health(
        self, state: phases.HealthState, generation: int, error: str | None = None
    ) -> phases.HealthWrite:
        """Fail the first ``disconnected`` write, then behave normally.

        Returns
        -------
        int
            The real store cursor after the injected fault is consumed.

        Raises
        ------
        OperationalError
            Once, on the first source-loss health write.
        """
        if state == "disconnected" and not self.failed.is_set():
            self.failed.set()
            # A real storage retry can stall far longer than the healthy window.
            self.now += HEALTHY_SECONDS * 2
            raise OperationalError("health", {}, sqlite3.OperationalError())
        return await self._original(state, generation, error)

    async def sleep(self, delay: float) -> None:
        """Hold the collector at the reconnect wait, letting retries proceed.

        The one-second source-loss retry sleep returns immediately so the
        retry can complete; the reconnect wait is recorded and held.
        """
        if delay != _REFRESH_INTERVAL and delay >= UPSTREAM_FLOOR_SECONDS:
            self.delays.append(delay)
            self.reached.set()
            await asyncio.Event().wait()
            return
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_source_loss_storage_retry_does_not_reset_the_backoff(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unbounded storage retry while persisting loss is not healthy time.

    The collector measures the healthy window at the observer's exit. If it
    measured the whole generation instead, a storage outage during
    ``record_source_loss`` would exceed ``HEALTHY_SECONDS`` and reset the
    escalated refusal delay to the one-second base.
    """
    executable = _exiting_lody(tmp_path, has_error=True)
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'outage.sqlite3'}", "workspace")
    await store.initialize()
    wait = _StorageOutageWait(store)
    monkeypatch.setattr(store, "health", wait.health)
    # Pre-escalate the delay so a reset to BASE_SECONDS is detectable.
    backoff = ObserverBackoff(clock=lambda: wait.now, randbelow=lambda _limit: 0)
    _intentional_refusal(backoff)
    _intentional_refusal(backoff)
    monkeypatch.setattr(observation, "ObserverBackoff", lambda **_kw: backoff)

    async def body() -> None:
        """Wait for the reconnect and prove the health write failed once."""
        await wait.reached.wait()
        assert wait.failed.is_set(), "The source-loss write must fail once."

    try:
        await _drive_until_reconnect(store, executable, wait.sleep, body)
    finally:
        await store.close()
    assert wait.delays[0] == 240, (
        "The escalated 240 s delay must survive the storage retry; a reset to "
        "the 60 s floor would prove the wait counted as healthy time."
    )


@pytest.mark.asyncio
async def test_a_protocol_rejection_after_a_diagnostic_becomes_a_refusal(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record rejected after a Lody diagnostic keeps the refusal.

    The stream can fail after an accepted diagnostic — here an over-long record
    rejected at the protocol's size bound. The failure ends the loop before the
    normal ``exit_error`` call, so without the guard it reaches
    ``_observe_generation`` as a plain ``ProtocolError``; the reconnect then
    uses the short cap and health shows the stream text, not Lody's headline.

    The reader limit is raised above the whole line so the record reaches the
    protocol's one-megabyte bound; the stock 64 KiB limit would make
    ``readline`` fail first and mask the protocol path.
    """
    line = (FIXTURES / "lody-observer-error.jsonl").read_text()
    oversized = '{"version":1,"streamId":"fake","sequence":2,"type":"ready"}'
    oversized += "x" * (MAX_LINE_BYTES + 1)
    stdout = asyncio.StreamReader(limit=2 * MAX_LINE_BYTES)
    stdout.feed_data(storage_support.observer_frame("lody-observer.jsonl"))
    stdout.feed_data(line.encode())  # the fixture already ends in a newline
    stdout.feed_data(oversized.encode() + b"\n")
    monkeypatch.setattr(
        lody_source,
        "observer_lines",
        functools.partial(controlled_observer_lines, stdout=stdout),
    )
    async with storage_support.opened_store(tmp_path) as store:
        collector = observation.Collector.primary(
            store, "leynos", options=CollectorOptions(github=False)
        )
        collector.generation = await store.begin_generation()
        with pytest.raises(UpstreamObserverError) as raised:
            await collector._follow()
    assert "Lody observer error: Streams sync failed: server_error" in str(
        raised.value
    ), "A failure after a diagnostic must keep Lody's headline."
    assert "one-megabyte limit" in str(raised.value.__cause__), (
        "The protocol size bound, not the reader, must reject the record."
    )


def _refusing_ports(
    blocked: asyncio.Event | None = None, *, is_timeout: bool = False
) -> SourcePorts:
    """Provide an attachment that fails while closing after a refusal.

    Returns
    -------
    SourcePorts
        An empty catalogue and a stream optionally held for cancellation.
    """

    async def records() -> cabc.AsyncIterator[SourceDiagnostic]:
        """Signal the test once the collector consumed the refusal.

        Yields
        ------
        SourceDiagnostic
            An already sanitized source refusal.
        """
        yield SourceDiagnostic("Rate limited")
        if blocked is not None:
            blocked.set()
            await asyncio.Event().wait()

    async def close(*_args: object) -> None:
        """Fail at exit, optionally via a real asyncio deadline.

        Raises
        ------
        OSError
            If the transport fails or its deadline expires.
        """
        if is_timeout:
            async with asyncio.timeout(0):
                await asyncio.sleep(0)
        message = "/private/socket"
        raise OSError(message)

    attachment = mock.MagicMock(
        __aenter__=mock.AsyncMock(side_effect=records),
        __aexit__=mock.AsyncMock(side_effect=close),
    )
    page = CataloguePage(workspace_id="w1", sessions=[])
    catalogue = mock.Mock(discover=mock.AsyncMock(return_value=page))
    return SourcePorts(catalogue, mock.Mock(return_value=attachment))


@pytest.mark.asyncio
@pytest.mark.parametrize("is_timeout", [False, True])
async def test_refusal_survives_teardown_and_polls_during_backoff(
    tmp_path: pathlib.Path,
    *,
    is_timeout: bool,
) -> None:
    """Transport cleanup cannot replace a refusal or shorten its reconnect delay."""
    wait = _ReconnectWait()
    options = CollectorOptions(
        source_ports=_refusing_ports(is_timeout=is_timeout),
        github=False,
        sleep=wait.sleep,
    )
    async with storage_support.opened_store(tmp_path) as store:
        collector = observation.Collector.primary(store, "selector", options=options)
        collector.generation = await store.begin_generation()
        refusal = await collector._observe_generation(None, ObserverBackoff())
        assert refusal == "Rate limited; observer exited.", "Keep refusal."
        task = asyncio.create_task(collector.run())
        try:
            async with asyncio.timeout(5):
                await wait.reached.wait()
                assert wait.delays[0] >= UPSTREAM_FLOOR_SECONDS, (
                    "Use the refusal backoff."
                )
                await wait.refreshed_while_waiting.wait()
            health = as_snapshot(await store.snapshot())["collector"]
            assert health["state"] == "disconnected", "Retain refused state."
            assert health["lastError"] == refusal, "Retain only the refusal."
        finally:
            await cancel_and_reap((task,))


@pytest.mark.asyncio
async def test_cancelled_attachment_stays_cancelled_if_teardown_fails(
    tmp_path: pathlib.Path,
) -> None:
    """An exit error must not turn shutdown into a reconnect."""
    blocked = asyncio.Event()
    options = CollectorOptions(source_ports=_refusing_ports(blocked), github=False)
    async with storage_support.opened_store(tmp_path) as store:
        collector = observation.Collector.primary(store, "selector", options=options)
        collector.generation = await store.begin_generation()
        observe = collector._observe_generation(None, ObserverBackoff())
        task = asyncio.create_task(observe)
        try:
            await asyncio.wait_for(blocked.wait(), timeout=5)
        finally:
            await cancel_and_reap((task,))
        assert task.cancelled(), "Preserve cancellation across attachment teardown."
