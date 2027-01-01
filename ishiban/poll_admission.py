"""Check a quiet-session poll again at the moment it could start a process.

A poll is chosen first and only then waits for a shared process permit. During
that wait the observer can report a rate limit, or the session can change. Each
``QuietPoller`` therefore owns one ``PollGate``. The collector guards every
permit that its poll readers use with that gate, and the poller binds a separate
check to each read and its child tasks. Each check runs after the permit is
gained and before the caller starts a process.

Family recency and other reads use the same permits without the guard.
"""

import contextlib
import contextvars
import dataclasses as dc
import typing as typ

from ishiban.session_read_ports import COLLECTOR_LODY_CONCURRENCY
from ishiban.session_read_results import PollDeclinedError as PollDeclinedError
from ishiban.shared_admission import SharedAdmission

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from ishiban.shared_admission import AdmissionCheck


@dc.dataclass(slots=True)
class PollAttempt:
    """Keep the admission decision local to the read and its child tasks."""

    check: AdmissionCheck
    has_started: bool = False
    was_declined: bool = False

    async def admit(self) -> None:
        """Record a refusal even when a provider returns it as a typed result.

        Raises
        ------
        PollDeclinedError
            For example, when the session was archived while waiting.
        """
        try:
            await self.check()
        except PollDeclinedError:
            self.was_declined = True
            raise
        self.has_started = True

    def decline(self) -> None:
        """Treat this poll as never started, so its session keeps its place."""
        self.was_declined = True


class PollGate:
    """Share generation-owned permits without sharing a poll's decision."""

    def __init__(self) -> None:
        """Keep an independent context for each reader group."""
        self._current: contextvars.ContextVar[PollAttempt | None] = (
            contextvars.ContextVar("poll_attempt", default=None)
        )

    @contextlib.contextmanager
    def checking(self, check: AdmissionCheck) -> cabc.Iterator[PollAttempt]:
        """Bind a check for this poll, including any shielded provider loads.

        Yields
        ------
        PollAttempt
            For example, a disconnected peer leaves both flags false.
        """
        attempt = PollAttempt(check)
        with self._current.set(attempt):
            yield attempt

    async def _before_start(self) -> None:
        """Keep the originating check on a loader even after a reconnect."""
        if (attempt := self._current.get()) is not None:
            await attempt.admit()

    def guard(self, permits: asyncio.Semaphore) -> SharedAdmission:
        """Give a poll reader the shared permits behind this gate.

        Returns
        -------
        SharedAdmission
            Its own capacity never binds, because it equals the most permits
            that a collector's readers share.
        """
        return SharedAdmission(COLLECTOR_LODY_CONCURRENCY, permits, self._before_start)
