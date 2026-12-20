"""Orchestrate bounded collector enrichment reads and guarded quiet commits.

``ishiban.activity_enrichment.CollectorEnricher`` selects one bounded page,
supplies explicit ``ishiban.enrichment_readers`` ports and calls
``EnrichmentSweepExecutor.run_sweep``. The executor resolves those ports via
``resolve_sweep_readers``, bounds activity and recency workers through
``run_bounded_workers`` and hands verified observations to
``ishiban.enrichment_commits.EnrichmentCommitDispatcher``.

Reader creation is exposed by ``EnrichmentSweepExecutor.create_readers`` for
callers that own a pair. Idle-contradiction policy lives in
``ishiban.enrichment_idle.IdleContradictionPolicy`` and sweep logging lives in
``ishiban.enrichment_sweep_logging.SweepSummary``. After a quiet activity
commit the executor reselects recency candidates from the updated snapshot
through ``ishiban.enrichment_selection.reselect_recency_candidates``.
"""

import dataclasses as dc
import functools
import typing as typ

from ishiban import diagnostics
from ishiban.enrichment_candidates import (
    RecencyCandidate,
    UnknownActivityCandidate,
)
from ishiban.enrichment_commits import EnrichmentCommitDispatcher
from ishiban.enrichment_idle import IdleContradictionPolicy
from ishiban.enrichment_readers import (
    ActivityReadPort,
    EnrichmentReaderPorts,
    OwnedReaders,
    ShowReadPort,
    SweepReaders,
    create_owned_readers,
    opened_reader_ports,
    resolve_sweep_readers,
)
from ishiban.enrichment_selection import reselect_recency_candidates
from ishiban.enrichment_sweep_logging import SweepSummary
from ishiban.provider_sweep import provider_sweep
from ishiban.runtime_evidence import STALE_ACTIVE_STATES
from ishiban.session_read_results import ReadStatus
from ishiban.session_registry import belongs_to_legacy
from ishiban.session_show import SessionShowMetadata, ShowReadEvidence
from ishiban.storage.collector_boundary import storage_call
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from ishiban import session_reads, storage
    from ishiban.domain import CatalogueFacts, IdleStatusReader, ObservedSession

ENRICHMENT_WORKER_CONCURRENCY = 2


@dc.dataclass(frozen=True, slots=True)
class EnrichmentCounts:
    """Number of quiet activity and family-recency projections committed."""

    activity_enriched: int
    recency_enriched: int


@dc.dataclass(slots=True)
class _CountedWorker[Candidate]:
    """Count quiet commits from one bounded enrichment worker callback."""

    process: cabc.Callable[[Candidate], cabc.Awaitable[int | None]]
    committed: int = 0
    refused: int = 0

    async def __call__(self, candidate: Candidate) -> None:
        """Process one candidate and add its committed result to this sweep."""
        result = await self.process(candidate)
        # Count after the await so two workers cannot both read an old total.
        if result is None:
            self.refused += 1
        else:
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
    catalogue_sessions: cabc.Sequence[CatalogueFacts]
    recency_start: int


@dc.dataclass(frozen=True, slots=True)
class SweepRequest:
    """Selected candidates and explicit reader source for one sweep."""

    generation: int
    activity_candidates: cabc.Sequence[UnknownActivityCandidate]
    recency_candidates: cabc.Sequence[RecencyCandidate]
    readers: EnrichmentReaderPorts


async def _read_activity_observation(
    candidate: UnknownActivityCandidate,
    reader: ActivityReadPort,
) -> ObservedSession | None:
    """Read one candidate's verified persisted observation.

    Returns
    -------
    ObservedSession or None
        Synced persisted evidence for the candidate's fence, or ``None`` when
        the read is unavailable or not eligible for enrichment.
    """
    observed = await reader(
        candidate.session_id,
        candidate.expected_activity_event_id,
        candidate.expected_enrichment_fence_id,
    )
    if observed is None or observed.session_id != candidate.session_id:
        return None
    if observed.source != "persisted" or observed.freshness != "synced":
        return None
    return observed


async def _read_recency_metadata(
    candidate: RecencyCandidate,
    reader: ShowReadPort,
) -> SessionShowMetadata | None:
    """Probe one family member with its captured message evidence.

    Returns
    -------
    SessionShowMetadata or None
        Verified history metadata, or ``None`` when unavailable.
    """
    return await reader(
        candidate.session_id,
        candidate.expected_activity_event_id,
        ShowReadEvidence(
            message_at=candidate.last_message_at,
            enrichment_fence=candidate.expected_enrichment_fence_id,
            message_revision=candidate.expected_message_evidence_revision,
        ),
    )


class EnrichmentSweepExecutor:
    """Run bounded enrichment reads over explicit reader ports.

    ``SweepInputs`` binds the store, clock, catalogue and reader budget.
    ``create_readers`` owns construction of one collector reader pair, while
    ``run_sweep`` resolves caller-supplied ports, runs the bounded workers and
    logs one ``SweepSummary``. The executor never creates or closes readers
    itself.
    """

    def __init__(
        self,
        inputs: SweepInputs,
        *,
        owner_reads: session_reads.SessionReads | None = None,
    ) -> None:
        """Bind a sweep to its store, reader budget and catalogue evidence."""
        self.store = inputs.store
        self.workspace = inputs.workspace
        self.executable = inputs.executable
        self.clock_ms = inputs.clock_ms
        self.owner_reads = owner_reads
        self.semaphore = inputs.semaphore
        self.idle_status_reader = inputs.idle_status_reader
        self._catalogue_sessions = inputs.catalogue_sessions
        self._recency_start = inputs.recency_start
        self._commits = EnrichmentCommitDispatcher(self.store, self.clock_ms)

    def create_readers(self) -> OwnedReaders:
        """Build fresh bounded readers sharing the collector semaphore.

        Returns
        -------
        OwnedReaders
            Activity and session-show readers owned by the calling scope.
        """
        return create_owned_readers(
            self.store.workspace_id,
            self.workspace,
            self.executable,
            semaphore=self.semaphore,
        )

    async def _enrich_activity_one(
        self,
        candidate: UnknownActivityCandidate,
        generation: int,
        readers: SweepReaders,
    ) -> int | None:
        """Observe, reconcile and commit one unknown session's quiet evidence.

        Returns
        -------
        int or None
            Return ``None`` for foreign owners, 1 for commits and 0 otherwise.
        """
        if not await storage_call(
            belongs_to_legacy(
                self.store.registry, self.store.workspace_id, candidate.session_id
            )
        ):
            return await self._provider_activity(candidate)
        observed = await _read_activity_observation(candidate, readers.activity)
        if observed is None:
            return 0
        reconciled = await IdleContradictionPolicy(readers.idle_status).resolve(
            candidate, observed
        )
        if reconciled is None:
            return 0
        return await self._commits.commit_activity(candidate, reconciled, generation)

    async def _provider_activity(
        self, candidate: UnknownActivityCandidate
    ) -> int | None:
        """Read a secondary session without consulting legacy idle status.

        Returns
        -------
        int or None
            Return 1 for a commit and None for an ownership refusal. Unavailable,
            unsupported, stale and missing reads each log a reason and return 0,
            as do other non-available statuses. For example, even a stale result
            carrying evidence cannot commit. Ineligible observations return 0.
        """
        scope = await provider_sweep(self.owner_reads, candidate.session_id)
        if scope is None:
            return None
        result = await storage_call(
            scope.reads.activity_result(candidate.session_id, scope.projection)
        )
        if result.status is not ReadStatus.AVAILABLE:
            provider_tag = diagnostics.identity_tag(scope.owner.provider_instance)
            diagnostics.get_logger(diagnostics.COLLECTOR).debug(
                f"operation=provider_activity category={result.status.value} "
                f"provider_tag={provider_tag} "
                f"session_tag={diagnostics.identity_tag(candidate.session_id)}"
            )
            return 0
        observed = result.value
        if observed is None:
            return 0
        if observed.source != "persisted" or observed.freshness != "synced":
            return 0
        if candidate.catalogue_idle and observed.state in STALE_ACTIVE_STATES:
            return 0
        commits = dc.replace(
            self._commits, provider_instance=scope.owner.provider_instance
        )
        return await commits.commit_activity(candidate, observed, scope.generation)

    async def _enrich_recency_one(
        self,
        candidate: RecencyCandidate,
        generation: int,
        reader: ShowReadPort,
    ) -> int | None:
        """Probe one multi-session family member and persist its recency.

        Returns
        -------
        int or None
            Return ``None`` for foreign owners, 1 for commits and 0 otherwise.
        """
        if not await storage_call(
            belongs_to_legacy(
                self.store.registry, self.store.workspace_id, candidate.session_id
            )
        ):
            scope = await provider_sweep(self.owner_reads, candidate.session_id)
            if scope is None:
                return None
            result = await storage_call(
                scope.reads.lookup(
                    candidate.session_id,
                    scope.projection,
                    lambda ports: ports.recency,
                    show=True,
                )
            )
            if result.value is None:
                return 0
            commits = dc.replace(
                self._commits, provider_instance=scope.owner.provider_instance
            )
            return await commits.commit_recency(
                candidate, result.value, scope.generation
            )
        metadata = await _read_recency_metadata(candidate, reader)
        if metadata is None or metadata.session_id != candidate.session_id:
            return 0
        return await self._commits.commit_recency(candidate, metadata, generation)

    async def run_sweep(self, request: SweepRequest) -> EnrichmentCounts:
        """Execute selected enrichment tasks through a bounded worker pool.

        Returns
        -------
        EnrichmentCounts
            Counts of committed activity and recency updates.
        """
        recency_candidates = request.recency_candidates
        started_ms = self.clock_ms()
        activity_candidates_count = len(request.activity_candidates)
        async with opened_reader_ports(
            request.readers,
            create_owned=self.create_readers,
        ) as source:
            resolved = resolve_sweep_readers(
                source,
                default_idle_status=self.idle_status_reader,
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
                    refreshed = await reselect_recency_candidates(
                        self.store,
                        self._catalogue_sessions,
                        recency_start=self._recency_start,
                    )
                    if refreshed is not None:
                        recency_candidates = refreshed
                await run_bounded_workers(
                    recency_candidates,
                    recency_worker,
                    concurrency=ENRICHMENT_WORKER_CONCURRENCY,
                )
            finally:
                SweepSummary(
                    unknown_candidates=activity_candidates_count,
                    recency_candidates=len(recency_candidates),
                    activity_committed=activity_worker.committed,
                    recency_committed=recency_worker.committed,
                    refused=activity_worker.refused + recency_worker.refused,
                    elapsed_ms=max(0, self.clock_ms() - started_ms),
                ).log()
        return EnrichmentCounts(
            activity_worker.committed,
            recency_worker.committed,
        )
