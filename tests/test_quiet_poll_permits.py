"""Check that every process a poll can start waits behind the last check."""

import asyncio
import contextlib
import dataclasses as dc
import typing as typ
from unittest import mock

import msgspec
import pytest
import storage_support
from lody_process_support import create_fake_lody
from quiet_collector_support import poll_generation
from quiet_poll_support import VirtualTime
from test_quiet_poll_end_to_end import _entry
from test_session_reads import _owner_row

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_polls import guarded_reads
from ishiban.poll_admission import PollDeclinedError, PollGate
from ishiban.session_reads import ReadCapabilities, ReadStatus, SessionReads
from ishiban.source_supervision import SourceSupervision
from ishiban.storage.session_queries import session_queries
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.session_reads import GenerationReads
    from ishiban.storage import Store


class _HeldPermit(asyncio.Semaphore):
    """Hold the only process permit until the test releases it."""

    def __init__(self) -> None:
        """Start with the permit taken."""
        super().__init__(0)
        self.is_wanted = asyncio.Event()
        self.is_returned = asyncio.Event()

    async def acquire(self) -> typ.Literal[True]:
        """Report that a poll is waiting, then wait.

        Returns
        -------
        bool
            True once the test has granted the permit.
        """
        self.is_wanted.set()
        return await super().acquire()

    def grant(self) -> None:
        """Let the waiting poll have the permit."""
        super().release()

    def release(self) -> None:
        """Report that the poll gave the permit back."""
        super().release()
        self.is_returned.set()


async def _store_session(store: Store, state: str) -> int:
    """Store ``s1`` from one generation, and begin the next.

    Returns
    -------
    int
        The generation that polls it.
    """
    session = storage_support.observed_session(state=state)
    event = storage_support.envelope(
        1, options=storage_support.EventOptions(session=session)
    )
    await store.ingest(event, await store.begin_generation())
    await store.catalogue(_entry("s1"), 1)
    return await store.begin_generation()


def _collector(
    store: Store, executable: pathlib.Path, permits: asyncio.Semaphore
) -> Collector:
    """Build a collector with a virtual pace and the given permits.

    Returns
    -------
    Collector
        Its CLI reads all start ``executable``.
    """
    return Collector.primary(
        store,
        "w1",
        options=CollectorOptions(
            github=False,
            executable=str(executable),
            poll_pacer=VirtualTime().pacer(),
            supervision=SourceSupervision(read_budget=permits),
        ),
    )


@contextlib.asynccontextmanager
async def _running_polls(
    collector: Collector, scope: GenerationReads | None
) -> cabc.AsyncIterator[None]:
    """Run the collector's queue for the length of the block.

    Yields
    ------
    None
        For example, while a poll waits for its permit.
    """
    polls = asyncio.create_task(collector.polls.run(poll_generation(collector, scope)))
    try:
        async with asyncio.timeout(20):
            yield
    finally:
        await cancel_and_reap((polls,))


@pytest.mark.asyncio
@pytest.mark.parametrize("is_scoped", [False, True], ids=["direct", "owner-reads"])
@pytest.mark.parametrize("is_archived", [False, True], ids=["live", "archived"])
@pytest.mark.parametrize("state", ["unknown", "idle", "running"])
async def test_no_kind_of_poll_starts_a_process_for_an_archived_session(
    tmp_path: pathlib.Path, state: str, *, is_archived: bool, is_scoped: bool
) -> None:
    """Archive a session while its poll waits, for each reader and route."""
    executable, calls = create_fake_lody(tmp_path / "bin", 'payload = "{}"')
    permit = _HeldPermit()
    async with storage_support.opened_store(tmp_path) as store:
        generation = await _store_session(store, state)
        collector = _collector(store, executable, permit)
        collector.generation = generation
        collector.live_background.note_catalogue({"s1": _entry("s1")})
        collector.stale_active.note_catalogue(frozenset({"s1"}))
        async with (
            collector._read_scope() as scope,
            _running_polls(collector, scope if is_scoped else None),
        ):
            await permit.is_wanted.wait()
            if is_archived:
                entry = msgspec.structs.replace(_entry("s1"), archived=True)
                await store.catalogue(entry, generation)
            permit.grant()
            await permit.is_returned.wait()
    assert calls.exists() is not is_archived, (
        "Only a session that is still live may start a process."
    )


@pytest.mark.asyncio
async def test_a_rate_limit_during_the_basis_query_starts_no_process(
    tmp_path: pathlib.Path,
) -> None:
    """Nothing may wait between a native probe's last check and its process."""
    executable, calls = create_fake_lody(tmp_path / "bin", 'payload = "{}"')
    async with storage_support.opened_store(tmp_path) as store:
        generation = await _store_session(store, "idle")
        collector = _collector(store, executable, asyncio.Semaphore(1))
        collector.generation = generation
        collector.live_background.note_catalogue({"s1": _entry("s1")})
        async with collector._read_scope() as scope:
            is_refused = asyncio.Event()

            def refuse(_session_id: str) -> object:
                """Report a rate limit while the stored row is read.

                Returns
                -------
                object
                    The marker that lets the real query answer.
                """
                collector.polls.poller.note_rate_limit()
                is_refused.set()
                return mock.DEFAULT

            query = mock.AsyncMock(
                wraps=scope.reads.queries.projection, side_effect=refuse
            )
            queries = dc.replace(scope.reads.queries, projection=query)
            reads = dc.replace(scope.reads, queries=queries)
            async with _running_polls(collector, dc.replace(scope, reads=reads)):
                await is_refused.wait()
                while collector.polls.poller.pacer.is_paused:
                    assert not calls.exists(), "Start nothing during the pause."
                    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_each_sources_own_limit_is_checked_too() -> None:
    """A provider with its own budget does not bypass the last check."""
    budget = asyncio.Semaphore(1)
    gate = PollGate()
    reads = guarded_reads(
        SessionReads(mock.Mock(), {}, source_budgets={"peer": budget}), gate
    )
    refuse = mock.AsyncMock(side_effect=PollDeclinedError)
    with gate.checking(refuse), pytest.raises(PollDeclinedError):
        await reads.source_budgets["peer"].acquire()
    assert not budget.locked(), "A declined poll gives the permit back."


@pytest.mark.asyncio
async def test_guarded_owner_lookup_reports_a_decline(
    tmp_path: pathlib.Path,
) -> None:
    """A refused permit must give a typed reply without entering the provider."""
    async with storage_support.opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        background = mock.AsyncMock(return_value=True)
        capabilities = ReadCapabilities(background=background)
        gate = PollGate()
        reads = guarded_reads(
            SessionReads(session_queries(store), {("local", "remote"): capabilities}),
            gate,
        )
        with gate.checking(mock.AsyncMock(side_effect=PollDeclinedError)):
            result = await reads.lookup(public, row, lambda p: p.background, show=False)
        assert result.status is ReadStatus.DECLINED, "Distinguish a refused permit."
        background.assert_not_awaited()


@pytest.mark.asyncio
async def test_overlapping_checks_keep_their_own_attempt() -> None:
    """Another task cannot change the decision of an already queued read."""
    gate = PollGate()
    permit = gate.guard(asyncio.Semaphore(1))
    first, second = mock.AsyncMock(), mock.AsyncMock()
    started = asyncio.Event()
    entered = asyncio.Event()

    async def wait_for_other() -> None:
        """Resume the original task once a second check is installed."""
        with gate.checking(first) as attempt:
            started.set()
            await entered.wait()
            async with permit:
                assert attempt.has_started, "Mark only the current attempt."

    async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
        pending = tasks.create_task(wait_for_other())
        await started.wait()
        with gate.checking(second):
            entered.set()
            await pending
    first.assert_awaited_once()
    second.assert_not_awaited()
