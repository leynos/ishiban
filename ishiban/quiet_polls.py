"""Poll quiet sessions one at a time, at the pace that the pacer allows.

``QuietPoller`` joins the pure ``QuietQueue`` to the clock, the pacer and the
reads that the collector supplies. It keeps its queue and pacer for the whole
collector lifetime, while each observer generation calls ``run`` with its own
readers. A reconnect therefore continues the queue instead of starting again,
and a poll that a disconnect cancels stays due.

A rate limit reported by the observer pauses every poll. Failed CLI reads do
not, because the bounded read reports no reason beyond a fixed category.
"""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.quiet_queue import PollOutcome, QuietQueue, QuietSession
from ishiban.quiet_selection import quiet_seconds
from ishiban.read_pacer import READ_INTERVAL_SECONDS, ReadPacer
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

LOGGER = diagnostics.get_logger("ishiban.quiet_polls")
RATE_LIMIT_PAUSE_SECONDS = 300.0


@dc.dataclass(frozen=True, slots=True)
class QuietScan:
    """Every live session at one wall-clock time."""

    sessions: cabc.Sequence[QuietSession]
    now_ms: int


type Scan = cabc.Callable[[], cabc.Awaitable[QuietScan]]
type ReadSession = cabc.Callable[[QuietSession], cabc.Awaitable[PollOutcome]]


@dc.dataclass(frozen=True, slots=True)
class QuietPoller:
    """Own one collector's queue and pace across observer generations."""

    pacer: ReadPacer = dc.field(default_factory=ReadPacer)
    queue: QuietQueue = dc.field(default_factory=QuietQueue, init=False)

    def note_rate_limit(self) -> None:
        """Pause all polls after Lody reports a rate limit.

        Repeated reports extend the pause and log nothing more.
        """
        if self.pacer.pause(RATE_LIMIT_PAUSE_SECONDS):
            LOGGER.warning(
                "operation=quiet_poll_pause category=rate_limited "
                f"pause_seconds={int(RATE_LIMIT_PAUSE_SECONDS)}"
            )

    async def run(self, scan: Scan, read: ReadSession) -> None:
        """Poll due sessions until cancelled, retrying storage outages.

        For example, a locked database logs one fixed warning and leaves the
        session due for a later slot. Any other error ends the task, whose
        owner reports it.
        """
        while True:
            await self.pacer.wait_ready()
            try:
                has_polled = await self._poll_next(scan, read)
            except StorageUnavailableError:
                LOGGER.warning("Quiet session poll storage unavailable; retrying.")
                has_polled = False
            if not has_polled:
                await self.pacer.sleep(READ_INTERVAL_SECONDS)

    async def _poll_next(self, scan: Scan, read: ReadSession) -> bool:
        """Scan, then read the first due session if the slot is still free.

        Returns
        -------
        bool
            False when nothing is due, or a pause began during the scan.
        """
        found = await scan()
        clock = self.pacer.clock
        self.queue.replace(
            found.sessions,
            now=clock(),
            quiet_for=lambda session: quiet_seconds(session, found.now_ms),
        )
        session = self.queue.next_due(clock())
        if session is None or not self.pacer.try_start():
            return False
        started_at = clock()
        try:
            outcome = await read(session)
        finally:
            self.pacer.finish()
        self.queue.finish(session.session_id, outcome, now=clock())
        LOGGER.info(
            f"operation=quiet_poll kind={session.kind} outcome={outcome} "
            f"sessions={len(self.queue)} "
            f"elapsed_ms={max(0, int((clock() - started_at) * 1000))}"
        )
        return True
