"""Typed injected readers for stale-active reconciliation tests."""

import dataclasses as dc
import typing as typ

from ishiban.stale_active_read import ObservedRead, ReadOutcome, UnavailableRead

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import ObservedSession
    from ishiban.stale_active_reconciler import TargetedReader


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
