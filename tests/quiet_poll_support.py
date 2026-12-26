"""Drive single-session polls directly, or on a virtual clock, in tests.

``probe_all``, ``reconcile_all`` and ``enrich_unknown`` ask one service about
every session it currently admits. They bypass the queue, so a test of fences,
commits or reader ownership does not depend on timing. ``VirtualTime`` supplies
the pacer's clock and sleep for tests of the queue itself.
"""

import asyncio
import dataclasses as dc
import typing as typ

from ishiban.quiet_queue import PollOutcome
from ishiban.read_pacer import ReadPacer
from ishiban.shared_admission import SharedAdmission

if typ.TYPE_CHECKING:
    from ishiban.activity_enrichment import CollectorEnricher
    from ishiban.enrichment_readers import EnrichmentReaderPorts
    from ishiban.live_background_probe import LiveBackgroundSweeper
    from ishiban.native_probe import NativePublisher, StatusReader
    from ishiban.session_reads import GenerationReads, SessionReads
    from ishiban.stale_active_reconciler import StaleActiveReconciler


class HorizonError(Exception):
    """End a queue at the horizon of its virtual clock."""


@dc.dataclass(slots=True)
class VirtualTime:
    """Advance a monotonic clock only when something sleeps on it."""

    now: float = 0.0
    sleeps: list[float] = dc.field(default_factory=list)

    async def sleep(self, delay: float) -> None:
        """Advance by ``delay`` and let every other ready task run."""
        self.sleeps.append(delay)
        self.now += delay
        await asyncio.sleep(0)

    def pacer(self) -> ReadPacer:
        """Build a pacer that waits on this clock.

        Returns
        -------
        ReadPacer
            Its first slot opens one interval from now.
        """
        return ReadPacer(lambda: self.now, self.sleep)

    def pacer_until(self, horizon: float) -> ReadPacer:
        """Build a pacer that ends its queue once this clock passes ``horizon``.

        Returns
        -------
        ReadPacer
            Its first sleep past the horizon raises ``HorizonError``.
        """

        async def sleep(delay: float) -> None:
            """Advance, then stop as when the collector stops.

            Raises
            ------
            HorizonError
                Past the horizon.
            """
            await self.sleep(delay)
            if self.now > horizon:
                raise HorizonError

        return ReadPacer(lambda: self.now, sleep)


def shared_permits(guarded: asyncio.Semaphore) -> asyncio.Semaphore:
    """Look behind a poll reader's guard for the limit that it uses.

    Returns
    -------
    asyncio.Semaphore
        The semaphore that keeps the count.

    Raises
    ------
    TypeError
        If the reader would skip a poll's last check.
    """
    if not isinstance(guarded, SharedAdmission):
        message = "Every poll reader needs the guard."
        raise TypeError(message)
    return guarded.shared


async def probe_all(
    sweeper: LiveBackgroundSweeper,
    persist_entry: NativePublisher,
    *,
    read_status: StatusReader | None = None,
    owner_reads: SessionReads | None = None,
) -> int:
    """Probe every published session once, in ID order.

    Returns
    -------
    int
        Number of stored memberships that changed.
    """
    options = {} if read_status is None else {"read_status": read_status}
    changed = [
        await sweeper.probe(
            session_id, persist_entry, owner_reads=owner_reads, **options
        )
        for session_id in sorted(sweeper.published_ids)
    ]
    return sum(changed)


async def reconcile_all(reconciler: StaleActiveReconciler, generation: int) -> int:
    """Repair every session that the catalogue reports idle, in ID order.

    Returns
    -------
    int
        Number of committed repairs.
    """
    async with reconciler.owned_reader() as reader:
        committed = [
            await reconciler.reconcile_session(session_id, generation, reader=reader)
            for session_id in sorted(reconciler.idle_ids)
        ]
    return sum(committed)


async def enrich_unknown(
    enricher: CollectorEnricher,
    generation: int,
    *,
    readers: EnrichmentReaderPorts,
    scope: GenerationReads | None = None,
) -> int:
    """Read every stored unknown session once, in stored order.

    Returns
    -------
    int
        Number of committed activity updates.
    """
    snapshot = await enricher.store.snapshot()
    rows = typ.cast("list[dict[str, object]]", snapshot["sessions"])
    unknown = [str(row["sessionId"]) for row in rows if row.get("state") == "unknown"]
    async with enricher.opened_readers(readers, scope) as source:
        outcomes = [
            await enricher.enrich_session(
                session_id, generation, readers=source, scope=scope
            )
            for session_id in unknown
        ]
    return outcomes.count(PollOutcome.CHANGED)
