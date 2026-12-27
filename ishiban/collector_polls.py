"""Connect the quiet-session queue to one collector's stores and readers.

``CollectorPolls`` supplies ``ishiban.quiet_polls`` with a scan of the live
sessions and with the one read that each ``PollKind`` needs: stale-active
repair, unknown-activity enrichment or native background status. Those
services keep their own fences and guarded commits. This module only routes to
them, so a poll can never write what its service would refuse.

``paced_idle_reader`` holds back the second CLI read that an observation can
need, because it starts another process within the same poll.
"""

import dataclasses as dc
import typing as typ

from ishiban.quiet_polls import PollPorts, QuietPoller, QuietScan
from ishiban.quiet_queue import PollKind, PollOutcome, QuietSession
from ishiban.quiet_selection import PollRoutes, QuietScope, quiet_session
from ishiban.session_registry import LEGACY_PROVIDER

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.activity_enrichment import CollectorEnricher
    from ishiban.domain import IdleStatusOutcome, IdleStatusReader
    from ishiban.enrichment_readers import EnrichmentReaderPorts, SweepReaderSource
    from ishiban.live_background_probe import LiveBackgroundSweeper
    from ishiban.native_probe import NativePublisher
    from ishiban.poll_admission import PollGate
    from ishiban.read_pacer import ReadPacer
    from ishiban.session_reads import GenerationReads, ProviderReaders, SessionReads
    from ishiban.stale_active_read import TargetedReader
    from ishiban.stale_active_reconciler import StaleActiveReconciler
    from ishiban.storage.poll_facts import PollFacts


def poll_routes(providers: ProviderReaders, *, has_lody: bool) -> PollRoutes:
    """List the providers that can answer each kind of poll.

    Returns
    -------
    PollRoutes
        For example, an injected primary without provider readers polls nothing.
    """
    legacy = {LEGACY_PROVIDER} if has_lody else set()
    # One provider can have a reader for each of several workspaces.
    peers = [
        (instance, ports)
        for (instance, _), ports in providers.items()
        if instance != LEGACY_PROVIDER
    ]
    return PollRoutes(
        activity=frozenset(legacy | {name for name, ports in peers if ports.activity}),
        background=frozenset(
            legacy | {name for name, ports in peers if ports.background}
        ),
        repairs_legacy=has_lody,
    )


def paced_idle_reader(read: IdleStatusReader, pacer: ReadPacer) -> IdleStatusReader:
    """Give an idle confirmation its own place in the pace.

    Returns
    -------
    IdleStatusReader
        A reader that starts no sooner than one interval after the
        observation that asked for it.
    """

    async def confirm(session_id: str) -> IdleStatusOutcome:
        """Wait for the next slot before starting the second process.

        Returns
        -------
        IdleStatusOutcome
            The wrapped reader's unchanged result.
        """
        await pacer.follow_on()
        return await read(session_id)

    return confirm


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class PollGeneration:
    """What one observer generation contributes to its polls."""

    number: int
    persist_native: NativePublisher
    readers: EnrichmentReaderPorts
    scope: GenerationReads | None = None


def guarded_reads(reads: SessionReads, gate: PollGate) -> SessionReads:
    """Put every provider's permits behind the queue's last check.

    Returns
    -------
    SessionReads
        The same readers and limits, for the use of polls only.
    """
    budgets = {key: gate.guard(value) for key, value in reads.source_budgets.items()}
    return dc.replace(
        reads, semaphore=gate.guard(reads.semaphore), source_budgets=budgets
    )


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class GenerationPolls:
    """Send each session of one generation to the service that can help it."""

    live_background: LiveBackgroundSweeper
    stale_active: StaleActiveReconciler
    enrichment: CollectorEnricher
    generation: PollGeneration
    activity_reader: SweepReaderSource
    repair_reader: TargetedReader

    async def read(self, session: QuietSession) -> PollOutcome:
        """Run the one service that applies to this session.

        Returns
        -------
        PollOutcome
            What the read contributed.
        """
        key, number = session.session_id, self.generation.number
        scope = self.generation.scope
        match session.kind:
            case PollKind.ACTIVITY:
                return await self.enrichment.enrich_session(
                    key, number, readers=self.activity_reader, scope=scope
                )
            case PollKind.REPAIR:
                has_changed = await self.stale_active.reconcile_session(
                    key, number, reader=self.repair_reader
                )
            case _:
                has_changed = await self.live_background.probe(
                    key,
                    self.generation.persist_native,
                    owner_reads=None if scope is None else scope.reads,
                )
        return PollOutcome.CHANGED if has_changed else PollOutcome.UNCHANGED


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class CollectorPolls:
    """Route polls to the services that one collector already owns."""

    facts: PollFacts
    routes: PollRoutes
    poller: QuietPoller
    live_background: LiveBackgroundSweeper
    stale_active: StaleActiveReconciler
    enrichment: CollectorEnricher
    clock_ms: cabc.Callable[[], int]

    async def scan(self, generation: int) -> QuietScan:
        """Describe every live session as the queue should see it now.

        Returns
        -------
        QuietScan
            Archived and removed sessions are absent.
        """
        rows = await self.facts.load()
        now_ms = self.clock_ms()
        scope = QuietScope(
            routes=self.routes,
            generation=generation,
            now_ms=now_ms,
            idle_ids=self.stale_active.idle_ids,
            published_ids=self.live_background.published_ids,
        )
        return QuietScan([quiet_session(row, scope) for row in rows], now_ms)

    async def record(self, session: QuietSession, outcome: PollOutcome) -> None:
        """Save final answers and turn checks before starting another poll."""
        if outcome is PollOutcome.SETTLED:
            # An overtaking update makes this write a no-op. The next scan
            # sees that update and starts the wait again.
            await self.facts.settle(session)
        if session.should_record_turn(outcome):
            await self.facts.record_checked_turn(session)

    async def run(self, generation: PollGeneration) -> None:
        """Poll until this generation ends, keeping the queue for the next one.

        Each generation opens its own readers, so a refusal cancels only its
        reads. On exit, invalidate the stale-active catalogue so the next
        generation must confirm contradictions against its own catalogue.
        """
        await self.live_background.wait_for_catalogue()
        gate, scope = self.poller.gate, generation.scope
        if scope is not None:
            scope = dc.replace(scope, reads=guarded_reads(scope.reads, gate))
        try:
            async with (
                self.enrichment.opened_readers(
                    generation.readers,
                    scope,
                    semaphore=gate.guard(self.enrichment.semaphore),
                ) as source,
                self.stale_active.owned_reader() as repair,
            ):
                polls = GenerationPolls(
                    live_background=self.live_background,
                    stale_active=self.stale_active,
                    enrichment=self.enrichment,
                    generation=dc.replace(generation, scope=scope),
                    activity_reader=source,
                    repair_reader=repair,
                )
                await self.poller.run(
                    PollPorts(
                        scan=lambda: self.scan(generation.number),
                        read=polls.read,
                        observe=self.facts.observe,
                        record=self.record,
                    )
                )
        finally:
            self.stale_active.invalidate_catalogue()
