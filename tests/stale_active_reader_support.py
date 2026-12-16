"""Typed injected readers for stale-active reconciliation tests."""

import asyncio
import contextlib
import dataclasses as dc
import logging
import typing as typ

from ishiban import diagnostics
from ishiban.domain import Envelope, ObservedSession
from ishiban.stale_active_read import ObservedRead, ReadOutcome, UnavailableRead

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import pytest

    from ishiban.stale_active_reconciler import TargetedReader


def error_records(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the messages of every ERROR record captured by ``caplog``.

    Femtologging delivers records on its dispatch worker, so drain the root
    handler before reading ``caplog``.

    Returns
    -------
    list[str]
        Rendered messages in capture order, without identity fields.
    """
    diagnostics.get_logger("root").flush_handlers()
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.ERROR
    ]


def idle_observation(*, freshness: str = "synced") -> ObservedSession:
    """Build a persisted idle result for a targeted session read.

    Returns
    -------
    ObservedSession
        One idle observation with controlled freshness.
    """
    return ObservedSession(
        session_id="s1",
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
