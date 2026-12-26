"""Typed injected readers for stale-active reconciliation tests."""

import asyncio
import contextlib
import dataclasses as dc
import logging
import typing as typ

from ishiban import diagnostics
from ishiban.domain import Envelope, ObservedSession, Turn
from ishiban.stale_active_candidates import IdleCatalogueRow
from ishiban.stale_active_read import ObservedRead, ReadOutcome, UnavailableRead

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import pytest

    from ishiban.stale_active_read import TargetedReader
    from ishiban.storage import Store


@dc.dataclass(frozen=True, slots=True)
class _SeededSession:
    """Optional catalogue and turn evidence for a stale-running fixture."""

    last_message_at: int | None = None
    latest_turn: Turn | None = None


@dc.dataclass(frozen=True, slots=True)
class _SeededReconcilerSetup:
    """Optional seed and publication fence for a seeded reconciler."""

    seed: _SeededSession | None = None
    publication_scope: (
        cabc.Callable[[], contextlib.AbstractAsyncContextManager[None]] | None
    ) = None


def _captured_records(
    caplog: pytest.LogCaptureFixture,
) -> list[logging.LogRecord]:
    """Drain Femtologging's dispatch worker and snapshot captured records.

    Returns
    -------
    list[logging.LogRecord]
        Records captured so far, in arrival order.
    """
    diagnostics.get_logger("root").flush_handlers()
    return list(caplog.records)


def error_records(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the messages of every ERROR record captured by ``caplog``.

    Femtologging delivers records on its dispatch worker, so drain the root
    handler before reading ``caplog``.

    Returns
    -------
    list[str]
        Rendered messages in capture order, without identity fields.
    """
    return [
        record.getMessage()
        for record in _captured_records(caplog)
        if record.levelno == logging.ERROR
    ]


def sweep_summaries(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Read only fixed aggregate reconciliation summaries from captured logs.

    Femtologging delivers records on its dispatch worker, so drain the root
    handler before reading ``caplog``.

    Returns
    -------
    list[str]
        Completed stale-active sweep summaries.
    """
    return [
        record.getMessage()
        for record in _captured_records(caplog)
        if "operation=stale_active_reconcile" in record.getMessage()
    ]


def idle_row(session_id: str) -> IdleCatalogueRow:
    """Build one typed idle catalogue row matching a stale session.

    Returns
    -------
    IdleCatalogueRow
        Domain-shaped catalogue identity reporting an idle status.
    """
    return IdleCatalogueRow(
        session_id=session_id,
        is_archived=False,
        last_message_at=1_796_840_000_000.0,
    )


async def seed_stale_sessions(store: Store, session_ids: list[str]) -> int:
    """Leave each session running in a generation that has since ended.

    Returns
    -------
    int
        The current generation, in which every session is a stale candidate.
    """
    ended = await store.begin_generation()
    for index, session_id in enumerate(session_ids):
        await store.ingest(
            Envelope(
                1,
                "stale-sessions",
                index + 1,
                1_796_839_000_000 + index,
                store.workspace_id,
                "session.changed",
                session_id,
                ObservedSession(
                    session_id=session_id,
                    machine_id="m1",
                    title=session_id,
                    state="running",
                    source="persisted",
                    freshness="synced",
                ),
            ),
            ended,
        )
    return await store.begin_generation()


async def store_evidence(
    store: Store,
) -> tuple[dict[str, object], list[dict[str, object]]]:
    """Capture the public snapshot and full journal for refusal comparisons.

    Returns
    -------
    tuple of dict and list
        The snapshot before a commit attempt and every journalled event.
    """
    return await store.snapshot(), await store.events(after=0)


async def assert_rejected_commit(
    store: Store,
    before: tuple[dict[str, object], list[dict[str, object]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Assert a catalogue-rejected commit changed no evidence and reported it.

    Raises
    ------
    AssertionError
        If projections, journal events, or the sweep summary changed.
    """
    if await store.snapshot() != before[0]:
        message = "A rejected commit must leave projections unchanged."
        raise AssertionError(message)
    if await store.events(after=0) != before[1]:
        message = "A rejected commit must not append a journal event."
        raise AssertionError(message)
    if not any(
        "catalogue_changed=1" in record and "committed=0" in record
        for record in sweep_summaries(caplog)
    ):
        message = "The sweep summary must report the catalogue-change rejection."
        raise AssertionError(message)


def blocking_reader_factory(
    read_started: asyncio.Event, release_read: asyncio.Event
) -> cabc.Callable[[], TargetedReader]:
    """Build a reader factory whose targeted read waits for the test.

    Returns
    -------
    collections.abc.Callable
        Factory returning a reader that signals start and waits for release.
    """

    async def observed(_session_id: str, _revision: int) -> ObservedSession:
        """Signal the in-flight read start and wait for release.

        Returns
        -------
        ObservedSession
            The persisted idle observation released by the test.
        """
        read_started.set()
        await release_read.wait()
        return idle_observation()

    return stub_reader_factory(observed)


def idle_observation(
    session_id: str = "s1", *, freshness: str = "synced"
) -> ObservedSession:
    """Build a persisted idle result for a targeted session read.

    Returns
    -------
    ObservedSession
        One idle observation with controlled freshness.
    """
    return ObservedSession(
        session_id=session_id,
        machine_id="m1",
        title="Parallelize core distance",
        state="idle",
        source="persisted",
        freshness=freshness,
    )


def targeted_envelope(
    workspace_id: str = "w1",
    session_id: str = "s1",
    *,
    source: str = "persisted",
    freshness: str = "synced",
) -> Envelope:
    """Build one targeted persisted observation for guarded-write checks.

    Returns
    -------
    Envelope
        A single-session snapshot eligible for guarded reconciliation.
    """
    return Envelope(
        1,
        "reconcile-test",
        1,
        1_796_840_010_000,
        workspace_id,
        "snapshot",
        session_id,
        ObservedSession(
            session_id=session_id,
            machine_id="m1",
            title="final",
            state="idle",
            source=source,
            freshness=freshness,
        ),
    )


@contextlib.asynccontextmanager
async def owned_blocked_reconcile(
    task: asyncio.Task[int], release: asyncio.Event
) -> cabc.AsyncIterator[asyncio.Task[int]]:
    """Release and reap a blocked reconciliation on every exit.

    Yields
    ------
    asyncio.Task[int]
        The reconciliation owned by the test body.
    """
    try:
        yield task
    finally:
        release.set()
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@dc.dataclass(slots=True)
class StubTargetedReader:
    """Adapt one test observation callback to a typed generation reader."""

    read_session: cabc.Callable[[str, int], cabc.Awaitable[ObservedSession | None]]

    async def read_outcome(
        self, session_id: str, revision: int, *, catalogue_revision: int | None = None
    ) -> ReadOutcome:
        """Return a typed result while keeping the callback's two arguments.

        Returns
        -------
        ReadOutcome
            The callback's observation or unavailable result.
        """
        del catalogue_revision
        observed = await self.read_session(session_id, revision)
        return ObservedRead(observed) if observed is not None else UnavailableRead()

    async def close(self) -> None:
        """Release the test reader, which owns no child subprocesses."""


def stub_reader_factory(
    read_session: cabc.Callable[[str, int], cabc.Awaitable[ObservedSession | None]],
) -> cabc.Callable[[], TargetedReader]:
    """Create one injected reader per direct reconciliation call.

    Returns
    -------
    collections.abc.Callable
        Factory for one typed test reader.
    """
    return lambda: StubTargetedReader(read_session)
