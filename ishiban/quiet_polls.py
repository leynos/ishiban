"""Poll quiet sessions one at a time, at the pace that the pacer allows.

``QuietPoller`` joins the pure ``QuietQueue`` to the clock, the pacer and the
reads that the collector supplies. It keeps its queue and pacer for the whole
collector lifetime, while each observer generation calls ``run`` with its own
readers. A reconnect therefore continues the queue instead of starting again,
and a poll that a disconnect cancels stays due.

A rate limit reported by the observer pauses every poll. Failed CLI reads do
not, because the bounded read reports no reason beyond a fixed category.

A poll can wait for a shared process permit after it was chosen. ``QuietPoller``
therefore checks the pause and the session again through its ``PollGate``. A
declined poll starts no process, records no outcome and leaves the session due.
"""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.domain import StorageUnavailableError
from ishiban.poll_admission import PollDeclinedError, PollGate
from ishiban.quiet_queue import PollOutcome, QuietQueue, QuietSession
from ishiban.quiet_selection import quiet_seconds
from ishiban.read_pacer import READ_INTERVAL_SECONDS, ReadPacer

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.quiet_queue import SessionActivity

LOGGER = diagnostics.get_logger("ishiban.quiet_polls")
RATE_LIMIT_PAUSE_SECONDS = 300.0


@dc.dataclass(frozen=True, slots=True)
class QuietScan:
    """Every live session at one wall-clock time."""

    sessions: cabc.Sequence[QuietSession]
    now_ms: int


type Scan = cabc.Callable[[], cabc.Awaitable[QuietScan]]
type ReadSession = cabc.Callable[[QuietSession], cabc.Awaitable[PollOutcome]]
type ObserveActivity = cabc.Callable[[str], cabc.Awaitable[SessionActivity | None]]
type Record = cabc.Callable[[QuietSession, PollOutcome], cabc.Awaitable[object]]


@dc.dataclass(frozen=True, slots=True)
class PollPorts:
    """What one observer generation supplies to the loop.

    ``observe`` reads one live session's stored activity again just before a
    process starts. ``record`` keeps what a completed poll
    established, for the next collector.
    """

    scan: Scan
    read: ReadSession
    observe: ObserveActivity
    record: Record


@dc.dataclass(frozen=True, slots=True)
class QuietPoller:
    """Own one collector's queue and pace across observer generations.

    ``unsaved`` holds at most the last outcome, until storage has accepted it.
    The next poll waits for that, also after a reconnect.
    """

    pacer: ReadPacer = dc.field(default_factory=ReadPacer)
    queue: QuietQueue = dc.field(default_factory=QuietQueue)
    gate: PollGate = dc.field(default_factory=PollGate)
    unsaved: list[tuple[QuietSession, PollOutcome]] = dc.field(default_factory=list)

    def note_rate_limit(self) -> None:
        """Pause all polls after Lody reports a rate limit.

        Repeated reports extend the pause and log nothing more.
        """
        if self.pacer.pause(RATE_LIMIT_PAUSE_SECONDS):
            LOGGER.warning(
                "operation=quiet_poll_pause category=rate_limited "
                f"pause_seconds={int(RATE_LIMIT_PAUSE_SECONDS)}"
            )

    async def run(self, ports: PollPorts) -> None:
        """Poll due sessions until cancelled, retrying storage outages.

        For example, a locked database logs one fixed warning. A session that
        was not read yet stays due for a later slot. Any other error ends the
        task, whose owner reports it.
        """
        while True:
            await self.pacer.wait_ready()
            try:
                has_polled = await self._poll_next(ports)
            except StorageUnavailableError:
                LOGGER.warning("Quiet session poll storage unavailable; retrying.")
                has_polled = False
            if not has_polled:
                await self.pacer.sleep(READ_INTERVAL_SECONDS)

    async def _poll_next(self, ports: PollPorts) -> bool:
        """Scan, then read the first due session if the slot is still free.

        Returns
        -------
        bool
            False when nothing is due, or a pause began during the scan.
        """
        await self._save_outcome(ports)
        found = await ports.scan()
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
        outcome = await self._read(session, ports)
        if outcome is not None:
            # The queue learns first, so a storage outage cannot repeat a read.
            self.queue.finish(session.session_id, outcome, now=clock())
            self.unsaved.append((session, outcome))
        LOGGER.info(
            f"operation=quiet_poll kind={session.kind} "
            f"outcome={outcome or 'declined'} "
            f"sessions={len(self.queue)} "
            f"elapsed_ms={max(0, int((clock() - started_at) * 1000))} "
            f"wait_seconds={int(self.queue.wait_seconds(session.session_id))}"
        )
        await self._save_outcome(ports)
        return True

    async def _save_outcome(self, ports: PollPorts) -> None:
        """Store the last outcome, and keep it here if storage is unavailable."""
        while self.unsaved:
            await ports.record(*self.unsaved[0])
            self.unsaved.pop(0)

    async def _read(
        self, session: QuietSession, ports: PollPorts
    ) -> PollOutcome | None:
        """Run the chosen read in the slot that the caller has started.

        Returns
        -------
        PollOutcome or None
            ``SKIPPED`` when the service found no reason or no way to read, and
            None when the last check declined the poll.
        """
        try:
            with self.gate.checking(self._admission(session, ports.observe)) as attempt:
                outcome = await ports.read(session)
        except PollDeclinedError:
            return None
        finally:
            self.pacer.finish()
        if outcome is PollOutcome.UNCHANGED and not attempt.has_started:
            return PollOutcome.SKIPPED
        return outcome

    def _admission(
        self, session: QuietSession, observe: ObserveActivity
    ) -> cabc.Callable[[], cabc.Awaitable[None]]:
        """Build the check that a poll repeats once it holds a permit.

        Returns
        -------
        Callable
            It raises ``PollDeclinedError`` during a pause, or once an update
            has restarted the session's wait or removed it from the queue.
        """

        async def check() -> None:
            """Look at the pause last, because the stored check can take time.

            Raises
            ------
            PollDeclinedError
                When the process must not start.
            """
            is_current = await observe(session.session_id) == session.activity
            if not is_current or self.pacer.is_paused:
                raise PollDeclinedError

        return check
