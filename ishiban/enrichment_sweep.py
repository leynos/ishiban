"""Orchestrate bounded collector enrichment reads and guarded quiet commits.

``ishiban.activity_enrichment.CollectorEnricher`` supplies explicit
``ishiban.enrichment_readers`` ports and calls this executor in two ways.
``run_recency`` reads one bounded page of family members through
``run_bounded_workers``. ``enrich_activity`` reads the single unknown session
that ``ishiban.quiet_polls`` chose. Both hand verified observations to
``ishiban.enrichment_commits.EnrichmentCommitDispatcher``.

Idle-contradiction policy lives in
``ishiban.enrichment_idle.IdleContradictionPolicy`` and logging lives in
``ishiban.enrichment_sweep_logging.SweepSummary``.
"""

import dataclasses as dc
import typing as typ

from ishiban.enrichment_commits import EnrichmentCommitDispatcher
from ishiban.enrichment_idle import IdleContradictionPolicy
from ishiban.enrichment_readers import (
    ActivityReadPort,
    ShowReadPort,
    SweepReaders,
    SweepReaderSource,
    resolve_sweep_readers,
)
from ishiban.enrichment_sweep_logging import SweepSummary
from ishiban.provider_enrichment import ProviderEnrichment
from ishiban.provider_sweep import provider_sweep
from ishiban.quiet_queue import PollOutcome
from ishiban.runtime_evidence import resolved_state
from ishiban.session_registry import belongs_to_legacy
from ishiban.session_show import SessionShowMetadata, ShowReadEvidence
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import domain, session_reads, storage
    from ishiban.enrichment_candidates import (
        RecencyCandidate,
        UnknownActivityCandidate,
    )

ENRICHMENT_WORKER_CONCURRENCY = 2


@dc.dataclass(slots=True)
class _CountedWorker:
    """Count quiet commits from one bounded enrichment worker callback."""

    process: cabc.Callable[[RecencyCandidate], cabc.Awaitable[int | None]]
    committed: int = 0
    refused: int = 0

    async def __call__(self, candidate: RecencyCandidate) -> None:
        """Process one candidate and add its committed result to this sweep."""
        result = await self.process(candidate)
        # Count after the await so two workers cannot both read an old total.
        if result is None:
            self.refused += 1
        else:
            self.committed += result


@dc.dataclass(frozen=True, slots=True)
class SweepInputs:
    """Evidence and readers bound to one collector enrichment call."""

    store: storage.Store
    clock_ms: cabc.Callable[[], int]
    idle_status_reader: domain.IdleStatusReader
    generation: int
    readers: SweepReaderSource


async def _read_activity_observation(
    candidate: UnknownActivityCandidate,
    reader: ActivityReadPort,
) -> domain.ObservedSession | None:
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

    ``SweepInputs`` binds the store, clock, generation and readers. The executor
    never creates or closes readers itself.
    """

    def __init__(
        self,
        inputs: SweepInputs,
        *,
        owner_reads: session_reads.SessionReads | None = None,
    ) -> None:
        """Bind the calls to their store, generation and readers."""
        self.store = inputs.store
        self.clock_ms = inputs.clock_ms
        self.owner_reads = owner_reads
        self._generation = inputs.generation
        self._readers: SweepReaders = resolve_sweep_readers(
            inputs.readers, default_idle_status=inputs.idle_status_reader
        )
        self._commits = EnrichmentCommitDispatcher(self.store, self.clock_ms)

    async def _route(
        self, session_id: str
    ) -> ProviderEnrichment | typ.Literal["legacy"] | None:
        """Choose the primary reader or capture the peer scope exactly once.

        Returns
        -------
        ProviderEnrichment, str or None
            For example, a disconnected peer has no route, so its candidate
            cannot use the legacy reader.
        """
        if await belongs_to_legacy(
            self.store.registry.owner, self.store.workspace_id, session_id
        ):
            return "legacy"
        scope = await provider_sweep(self.owner_reads, session_id)
        return None if scope is None else ProviderEnrichment(scope, self._commits)

    async def _read_activity(
        self, candidate: UnknownActivityCandidate
    ) -> int | PollOutcome | None:
        """Observe, reconcile and commit one unknown session's quiet evidence.

        Returns
        -------
        int, PollOutcome or None
            ``None`` for foreign owners, ``SETTLED`` when Lody itself does not
            know the state, ``FAILED`` without a usable answer, otherwise the
            number of commits.
        """
        route = await self._route(candidate.session_id)
        if route != "legacy":
            return None if route is None else await route.activity(candidate)
        observed = await _read_activity_observation(candidate, self._readers.activity)
        if observed is None:
            return PollOutcome.FAILED
        if resolved_state(observed) == "unknown":
            return PollOutcome.SETTLED
        reconciled = await IdleContradictionPolicy(self._readers.idle_status).resolve(
            candidate, observed
        )
        if reconciled is None:
            return PollOutcome.FAILED
        return await self._commits.commit_activity(
            candidate, reconciled, self._generation
        )

    async def enrich_activity(self, candidate: UnknownActivityCandidate) -> PollOutcome:
        """Read one unknown session and log its identity-free result.

        Returns
        -------
        PollOutcome
            ``SETTLED`` when a synced, persisted answer is still ``unknown``,
            and ``FAILED`` when a read gave no usable answer.
        """
        started_ms = self.clock_ms()
        result: int | PollOutcome | None = 0
        try:
            result = await self._read_activity(candidate)
        finally:
            SweepSummary(
                unknown_candidates=1,
                recency_candidates=0,
                activity_committed=int(result == 1),
                recency_committed=0,
                refused=int(result is None),
                elapsed_ms=max(0, self.clock_ms() - started_ms),
            ).log()
        if isinstance(result, PollOutcome):
            return result
        return PollOutcome.CHANGED if result else PollOutcome.UNCHANGED

    async def _enrich_recency_one(self, candidate: RecencyCandidate) -> int | None:
        """Probe one multi-session family member and persist its recency.

        Returns
        -------
        int or None
            Return ``None`` for foreign owners, 1 for commits and 0 otherwise.
        """
        route = await self._route(candidate.session_id)
        if route != "legacy":
            return None if route is None else await route.enrich_recency(candidate)
        metadata = await _read_recency_metadata(candidate, self._readers.show)
        if metadata is None or metadata.session_id != candidate.session_id:
            return 0
        return await self._commits.commit_recency(candidate, metadata, self._generation)

    async def run_recency(self, candidates: cabc.Sequence[RecencyCandidate]) -> int:
        """Read one recency page through a bounded worker pool.

        Returns
        -------
        int
            Count of committed recency updates.
        """
        started_ms = self.clock_ms()
        worker = _CountedWorker(self._enrich_recency_one)
        try:
            await run_bounded_workers(
                candidates, worker, concurrency=ENRICHMENT_WORKER_CONCURRENCY
            )
        finally:
            SweepSummary(
                unknown_candidates=0,
                recency_candidates=len(candidates),
                activity_committed=0,
                recency_committed=worker.committed,
                refused=worker.refused,
                elapsed_ms=max(0, self.clock_ms() - started_ms),
            ).log()
        return worker.committed
