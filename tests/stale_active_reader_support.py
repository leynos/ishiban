"""Typed injected readers for stale-active reconciliation tests."""

import asyncio
import contextlib
import dataclasses as dc
import typing as typ

from ishiban.domain import Envelope, ObservedSession
from ishiban.stale_active_read import ObservedRead, ReadOutcome, UnavailableRead

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.stale_active_reconciler import TargetedReader
    from ishiban.storage import Store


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


async def seed_running_page(store: Store, count: int) -> int:
    """Start a new generation after recording a page of active sessions.

    Returns
    -------
    int
        Generation in which the persisted page can be reconciled.
    """
    old_generation = await store.begin_generation()
    for index in range(count):
        session_id = f"s-{index:03d}"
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
            old_generation,
        )
    return await store.begin_generation()
