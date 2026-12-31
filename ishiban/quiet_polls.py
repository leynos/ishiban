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

from ishiban import diagnostics, enrichment_sweep_logging
from ishiban.domain import StorageUnavailableError
from ishiban.lody_admission import ON_SPENT
from ishiban.poll_admission import PollDeclinedError, PollGate
from ishiban.quiet_queue import PollOutcome, QuietQueue, QuietSession
from ishiban.quiet_selection import quiet_seconds
from ishiban.read_pacer import READ_INTERVAL_SECONDS, ReadPacer

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.quiet_queue import PollKind, SessionActivity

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
    report: cabc.Callable[[PollReport], None] = enrichment_sweep_logging.report_poll
    storage_retry: cabc.Callable[[], None] = enrichment_sweep_logging.report_retry


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class PollReport:
    """Describe one started poll without naming its session."""

    kind: PollKind | None
    outcome: PollOutcome | None
    sessions: int
    elapsed_seconds: float
    wait_seconds: float


class UnsavedOutcome:
    """Hold a poll's outcome until storage has accepted it.

    For example, a locked database delays the record. The same object then
    offers it again, also after a reconnect, so nothing is read twice.
    """

    def __init__(self) -> None:
        """Start with nothing to save."""
        self._held: tuple[QuietSession, PollOutcome] | None = None

    def hold(self, session: QuietSession, outcome: PollOutcome) -> None:
        """Keep one outcome. Save the previous one first."""
        self._held = (session, outcome)

    async def save(self, record: Record) -> None:
        """Store the outcome that is held, and keep it if ``record`` raises."""
        if self._held is not None:
            await record(*self._held)
            self._held = None


@dc.dataclass(frozen=True, slots=True)
class QuietPoller:
    """Own one collector's queue and pace across observer generations.

    The next poll waits until storage has accepted the ``unsaved`` outcome.
    """

    pacer: ReadPacer = dc.field(default_factory=ReadPacer)
    queue: QuietQueue = dc.field(default_factory=QuietQueue)
    gate: PollGate = dc.field(default_factory=PollGate)
    unsaved: UnsavedOutcome = dc.field(default_factory=UnsavedOutcome)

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
            try:
                with self.pacer.selection.participating(self.queue, self.pacer.clock):
                    await self._participate(ports)
            except StorageUnavailableError:
                ports.storage_retry()
                await self.pacer.sleep(READ_INTERVAL_SECONDS)

    async def _participate(self, ports: PollPorts) -> None:
        """Offer each successful scan until a storage failure or disconnect."""
        while True:
            await self.pacer.wait_ready()
            await self.unsaved.save(ports.record)
            report = await self._poll_next(ports)
            if report is None:
                await self.pacer.sleep(READ_INTERVAL_SECONDS)
            else:
                ports.report(report)
                await self.unsaved.save(ports.record)

    async def _poll_next(self, ports: PollPorts) -> PollReport | None:
        """Scan, then read the first due session if the slot is still free.

        Returns
        -------
        PollReport or None
            None when no session is due or admission was lost.
        """
        clock = self.pacer.clock
        async with self.pacer.poll_lock:
            await self.pacer.wait_ready()
            found = await ports.scan()
            self.queue.replace(
                found.sessions,
                now=clock(),
                quiet_for=lambda session: quiet_seconds(session, found.now_ms),
            )
            choice = self.pacer.selection.submit(self.queue, clock())
        session = await choice
        if session is None:
            return None
        async with self.pacer.poll_lock:
            if not self.pacer.try_start():
                return None
            started_at = clock()
            outcome = await self._read(session, ports)
        if outcome is not None:
            # The queue learns first, so a storage outage cannot repeat a read.
            self.queue.finish(session.session_id, outcome, now=clock())
            self.unsaved.hold(session, outcome)
        return PollReport(
            kind=session.kind,
            outcome=outcome,
            sessions=len(self.queue),
            elapsed_seconds=clock() - started_at,
            wait_seconds=self.queue.wait_seconds(session.session_id),
        )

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
            check = self._admission(session, ports.observe)
            with self.gate.checking(check) as attempt, ON_SPENT.set(attempt.decline):
                outcome = await ports.read(session)
        except PollDeclinedError:
            return None
        finally:
            self.pacer.finish()
        if attempt.was_declined:
            return None
        is_empty = outcome in {PollOutcome.UNCHANGED, PollOutcome.FAILED}
        if is_empty and not attempt.has_started:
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
