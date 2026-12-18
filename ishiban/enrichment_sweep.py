"""Execute bounded collector enrichment reads and guarded quiet commits."""

import dataclasses as dc
import functools
import typing as typ

from ishiban import diagnostics
from ishiban.enrichment_candidates import (
    RecencyCandidate,
    UnknownActivityCandidate,
    reconcile_idle_contradiction,
    select_recency_candidates,
)
from ishiban.enrichment_envelopes import build_targeted_envelope
from ishiban.enrichment_readers import (
    ActivityReader,
    ActivityReadPort,
    OwnedReaders,
    ShowReader,
    ShowReadPort,
    _activity_port,
    _show_port,
    closing_readers,
)
from ishiban.lazy_activity import LazyActivity, LazyActivityOptions
from ishiban.runtime_evidence import STALE_ACTIVE_STATES, RecencyUpdate
from ishiban.session_show import SessionShowReader, ShowReadEvidence
from ishiban.stale_active_reconciler import IdleStatusReader, ReconcileStamp
from ishiban.storage.enrichment_projections import typed_enrichment_projections
from ishiban.storage.enrichment_writer import (
    WatermarkObservation,
    enrich_unknown_activity,
    record_session_recency,
)
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from ishiban import protocol, storage

ENRICHMENT_WORKER_CONCURRENCY = 2
LOGGER = diagnostics.get_logger("ishiban.activity_enrichment")


@dc.dataclass(frozen=True, slots=True)
class EnrichmentCounts:
    """Number of quiet activity and family-recency projections committed."""

    activity_enriched: int
    recency_enriched: int


@dc.dataclass(frozen=True, slots=True)
class _SweepReaders:
    """Resolved async readers for one enrichment sweep."""

    activity: ActivityReadPort
    show: ShowReadPort
    idle_status: IdleStatusReader


@dc.dataclass(slots=True)
class _CountedWorker[Candidate]:
    """Count quiet commits from one bounded enrichment worker callback."""

    process: cabc.Callable[[Candidate], cabc.Awaitable[int]]
    committed: int = 0

    async def __call__(self, candidate: Candidate) -> None:
        """Process one candidate and add its committed result to this sweep."""
        result = await self.process(candidate)
        # Count after the await so two workers cannot both read an old total.
        self.committed += result


@dc.dataclass(frozen=True, slots=True)
class SweepInputs:
    """Evidence and resources bound to one collector enrichment sweep."""

    store: storage.Store
    workspace: str
    executable: str
    clock_ms: cabc.Callable[[], int]
    semaphore: asyncio.Semaphore
    idle_status_reader: IdleStatusReader
    catalogue_sessions: cabc.Sequence[protocol.RawSession]
    recency_start: int


@dc.dataclass(frozen=True, slots=True)
class SweepRequest:
    """Selected candidates and reader overrides for one sweep execution."""

    generation: int
    activity_candidates: cabc.Sequence[UnknownActivityCandidate]
    recency_candidates: cabc.Sequence[RecencyCandidate]
    readers: tuple[ActivityReader | None, ShowReader | None, IdleStatusReader | None]
    owned_readers: OwnedReaders | None = None
    show_port: ShowReadPort | None = None


def _needs_owned_readers(
    activity: ActivityReader | None,
    show: ShowReader | None,
    show_port: ShowReadPort | None,
) -> bool:
    """Select owned readers only for missing injected evidence ports.

    Returns
    -------
    bool
        Whether this sweep must create its own Lody reader pair.
    """
    if activity is None:
        return True
    if show is not None:
        return False
    return show_port is None


class EnrichmentSweepExecutor:
    """Own bounded readers and guarded writes for one catalogue generation."""

    def __init__(self, inputs: SweepInputs) -> None:
        """Bind a sweep to its store, reader budget and catalogue evidence."""
        self.store = inputs.store
        self.workspace = inputs.workspace
        self.executable = inputs.executable
        self.clock_ms = inputs.clock_ms
        self.semaphore = inputs.semaphore
        self.idle_status_reader = inputs.idle_status_reader
        self._catalogue_sessions = inputs.catalogue_sessions
        self._recency_start = inputs.recency_start

    def _new_readers(self) -> OwnedReaders:
        """Build fresh bounded readers sharing the collector semaphore.

        Returns
        -------
        OwnedReaders
            Activity and session-show readers for one generation lifecycle.
        """
        activity = LazyActivity(
            self.store.workspace_id,
            self.workspace,
            self.executable,
            options=LazyActivityOptions(semaphore=self.semaphore),
        )
        show = SessionShowReader(
            self.store.workspace_id,
            self.workspace,
            self.executable,
            semaphore=self.semaphore,
        )
        return activity, show

    async def _enrich_activity_one(
        self,
        candidate: UnknownActivityCandidate,
        generation: int,
        readers: _SweepReaders,
    ) -> int:
        """Observe one unknown session and commit quiet persisted evidence.

        Returns
        -------
        int
            ``1`` when a quiet activity row was committed, else ``0``.
        """
        observed = await readers.activity(
            candidate.session_id,
            candidate.expected_activity_event_id,
            candidate.expected_enrichment_fence_id,
        )
        if observed is None:
            return 0
        if observed.source != "persisted" or observed.freshness != "synced":
            return 0
        if candidate.catalogue_idle and observed.state in STALE_ACTIVE_STATES:
            is_idle = await readers.idle_status(candidate.session_id)
            if is_idle is None:
                return 0
            observed = reconcile_idle_contradiction(observed, is_confirmed_idle=is_idle)
        envelope = build_targeted_envelope(
            self.store.workspace_id,
            observed,
            ReconcileStamp(
                generation=generation,
                expected_activity_event_id=candidate.expected_activity_event_id,
                observed_at=self.clock_ms(),
            ),
            prefix=f"enrich:{candidate.expected_enrichment_fence_id}",
        )
        cursor = await enrich_unknown_activity(
            self.store.enrichment,
            WatermarkObservation(
                envelope=envelope,
                generation=generation,
                expected_activity_event_id=candidate.expected_activity_event_id,
                expected_enrichment_fence_id=candidate.expected_enrichment_fence_id,
            ),
        )
        return 1 if cursor is not None else 0

    async def _enrich_recency_one(
        self,
        candidate: RecencyCandidate,
        generation: int,
        reader: ShowReadPort,
    ) -> int:
        """Probe one multi-session family member and persist its recency.

        Returns
        -------
        int
            ``1`` when a recency projection changed and was committed, else ``0``.
        """
        basis = candidate.expected_activity_event_id
        metadata = await reader(
            candidate.session_id,
            basis,
            ShowReadEvidence(
                message_at=candidate.last_message_at,
                enrichment_fence=candidate.expected_enrichment_fence_id,
                message_revision=candidate.expected_message_evidence_revision,
            ),
        )
        if metadata is None:
            return 0
        cursor = await record_session_recency(
            self.store.enrichment,
            RecencyUpdate(
                session_id=candidate.session_id,
                latest_history_at=metadata.latest_history_at,
                expected_activity_event_id=basis,
                generation=generation,
                message_at=candidate.last_message_at,
                expected_enrichment_fence_id=candidate.expected_enrichment_fence_id,
                expected_stored_message_time_null=candidate.expected_stored_message_time_null,
                expected_message_evidence_revision=candidate.expected_message_evidence_revision,
            ),
        )
        return 1 if cursor is not None else 0

    def _resolve_readers(
        self,
        readers: tuple[
            ActivityReader | None, ShowReader | None, IdleStatusReader | None
        ],
        owned_readers: OwnedReaders | None,
        show_port: ShowReadPort | None,
    ) -> tuple[_SweepReaders, OwnedReaders | None]:
        """Resolve injected or owned readers for one enrichment sweep.

        Returns
        -------
        tuple[_SweepReaders, OwnedReaders | None]
            Resolved readers and any fresh readers owned by this sweep.
        """
        injected_activity, injected_show, injected_idle = readers
        idle_reader = injected_idle or self.idle_status_reader
        owned: OwnedReaders | None = None
        reader_pair = owned_readers
        if reader_pair is None:
            owned = (
                self._new_readers()
                if _needs_owned_readers(injected_activity, injected_show, show_port)
                else None
            )
            reader_pair = owned

        return (
            _SweepReaders(
                _activity_port(injected_activity, reader_pair),
                _show_port(injected_show, show_port, reader_pair),
                idle_reader,
            ),
            owned,
        )

    async def _run_sweep(self, request: SweepRequest) -> EnrichmentCounts:
        """Execute selected enrichment tasks through a bounded worker pool.

        Returns
        -------
        EnrichmentCounts
            Counts of committed activity and recency updates.
        """
        recency_candidates = request.recency_candidates
        started_ms = self.clock_ms()
        activity_candidates_count = len(request.activity_candidates)
        resolved, owned = self._resolve_readers(
            request.readers, request.owned_readers, request.show_port
        )
        activity_worker = _CountedWorker[UnknownActivityCandidate](
            functools.partial(
                self._enrich_activity_one,
                generation=request.generation,
                readers=resolved,
            )
        )
        recency_worker = _CountedWorker[RecencyCandidate](
            functools.partial(
                self._enrich_recency_one,
                generation=request.generation,
                reader=resolved.show,
            )
        )

        try:
            await run_bounded_workers(
                request.activity_candidates,
                activity_worker,
                concurrency=ENRICHMENT_WORKER_CONCURRENCY,
            )
            if activity_worker.committed:
                snapshot = await self.store.snapshot()
                if isinstance(sessions := snapshot.get("sessions"), list):
                    recency_candidates = select_recency_candidates(
                        typed_enrichment_projections(
                            typ.cast("cabc.Mapping[str, object]", item)
                            for item in sessions
                            if isinstance(item, dict)
                        ),
                        self._catalogue_sessions,
                        start_at=self._recency_start,
                    )
            await run_bounded_workers(
                recency_candidates,
                recency_worker,
                concurrency=ENRICHMENT_WORKER_CONCURRENCY,
            )
        finally:
            try:
                if owned is not None:
                    async with closing_readers(owned):
                        pass
            finally:
                LOGGER.info(
                    f"operation=collector_enrichment "
                    f"unknown_candidates={activity_candidates_count} "
                    f"recency_candidates={len(recency_candidates)} "
                    f"activity_committed={activity_worker.committed} "
                    f"recency_committed={recency_worker.committed} "
                    f"elapsed_ms={max(0, self.clock_ms() - started_ms)}"
                )
        return EnrichmentCounts(activity_worker.committed, recency_worker.committed)
