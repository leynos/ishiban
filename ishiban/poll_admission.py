"""Check a quiet-session poll again at the moment it could start a process.

A poll is chosen first and only then waits for a shared process permit. During
that wait the observer can report a rate limit, or the session can change. Each
``QuietPoller`` therefore owns one ``PollGate``. The collector guards every
permit that its poll readers use with that gate, and the poller sets the check
for the poll in progress. A guarded permit runs the check after it is gained
and before the caller starts a process.

Family recency and other reads use the same permits without the guard.
"""

import contextlib
import dataclasses as dc
import typing as typ

from ishiban.activity_enrichment import COLLECTOR_LODY_CONCURRENCY
from ishiban.shared_admission import SharedAdmission

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from ishiban.shared_admission import AdmissionCheck


class PollDeclinedError(Exception):
    """A poll lost its reason to read while it waited for a permit."""


@dc.dataclass(slots=True)
class PollAttempt:
    """Say whether a poll got as far as a permit to start a process."""

    has_started: bool = False


class PollGate:
    """Hold the check of the one poll that is in progress."""

    def __init__(self) -> None:
        """Start without a poll, so a guarded read needs only its permit."""
        self._check: AdmissionCheck | None = None
        self._attempt = PollAttempt()

    @contextlib.contextmanager
    def checking(self, check: AdmissionCheck) -> cabc.Iterator[PollAttempt]:
        """Apply ``check`` to every guarded permit gained in this block.

        ``check`` raises ``PollDeclinedError`` to stop the read.

        Yields
        ------
        PollAttempt
            Its ``has_started`` stays false when the block returns without a
            read, for example because the provider is disconnected. A poll's
            second CLI read is checked again.
        """
        self._check = check
        self._attempt = PollAttempt()
        try:
            yield self._attempt
        finally:
            self._check = None

    async def admit(self) -> None:
        """Run the current poll's check, which raises to decline."""
        if self._check is not None:
            await self._check()
        self._attempt.has_started = True

    def guard(self, permits: asyncio.Semaphore) -> SharedAdmission:
        """Give a poll reader the shared permits behind this gate.

        Returns
        -------
        SharedAdmission
            Its own capacity never binds, because it equals the most permits
            that a collector's readers share.
        """
        return SharedAdmission(COLLECTOR_LODY_CONCURRENCY, permits, self.admit)
