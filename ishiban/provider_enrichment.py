"""Route secondary activity and recency through the admitted provider scope.

The collector chooses the route. This unit checks peer outcomes, scopes the
commit dispatcher to the same owner, and preserves the captured generation.
Legacy idle checks and collector logging remain outside this unit.
"""

import dataclasses as dc
import typing as typ

from ishiban.quiet_queue import PollOutcome
from ishiban.runtime_evidence import STALE_ACTIVE_STATES, resolved_state
from ishiban.session_read_results import ReadStatus

if typ.TYPE_CHECKING:
    from ishiban import enrichment_candidates, session_reads
    from ishiban.enrichment_commits import EnrichmentCommitDispatcher
    from ishiban.provider_sweep import ProviderSweep

# A missing session or an unsupported read would only fail in the same way.
_RETRYABLE = frozenset({ReadStatus.UNAVAILABLE, ReadStatus.STALE, ReadStatus.PARTIAL})


@dc.dataclass(frozen=True, slots=True)
class ActivityResult:
    """Carry the scheduling outcome and the ownership decision independently."""

    outcome: PollOutcome
    was_refused: bool = False

    @property
    def commits(self) -> int:
        """Count only a confirmed change, never a skipped or failed read."""
        return int(self.outcome is PollOutcome.CHANGED)

    @classmethod
    def skipped(cls, status: ReadStatus) -> ActivityResult:
        """Map a non-available provider result to its scheduling consequence.

        Returns
        -------
        ActivityResult
            For example, a stale answer needs a retry, a decline has no answer.
        """
        if status is ReadStatus.DECLINED:
            return cls(PollOutcome.SKIPPED)
        return cls(
            PollOutcome.FAILED if status in _RETRYABLE else PollOutcome.UNCHANGED
        )

    @classmethod
    def from_commit(cls, count: int | None) -> ActivityResult:
        """Translate a single guarded write at the dispatcher boundary.

        Returns
        -------
        ActivityResult
            For example, a foreign owner refuses the write without a change.
        """
        outcome = PollOutcome.CHANGED if count else PollOutcome.UNCHANGED
        return cls(outcome, was_refused=count is None)


@dc.dataclass(frozen=True, slots=True)
class ProviderEnrichment:
    """Commit only eligible reads of one secondary owner."""

    scope: ProviderSweep
    dispatcher: EnrichmentCommitDispatcher

    @property
    def commits(self) -> EnrichmentCommitDispatcher:
        """Bind the writer to the same provider as the admitted read."""
        return dc.replace(
            self.dispatcher, provider_instance=self.scope.owner.provider_instance
        )

    async def activity(
        self, candidate: enrichment_candidates.UnknownActivityCandidate
    ) -> ActivityResult:
        """Check provider status before considering a quiet activity commit.

        Returns
        -------
        ActivityResult
            For example, stale evidence is retryable and commits nothing.
        """
        scope = self.scope
        reads: session_reads.SessionReads = scope.reads
        result = await reads.polled_activity(candidate.session_id, scope.projection)
        if result.status is not ReadStatus.AVAILABLE:
            scope.reads.events.activity_skipped(
                scope.owner.provider_instance, candidate.session_id, result.status
            )
            return ActivityResult.skipped(result.status)
        observed = result.value
        if observed is None:
            return ActivityResult(PollOutcome.UNCHANGED)
        if observed.source != "persisted" or observed.freshness != "synced":
            return ActivityResult(PollOutcome.FAILED)
        if resolved_state(observed) == "unknown":
            return ActivityResult(PollOutcome.SETTLED)
        if candidate.catalogue_idle and observed.state in STALE_ACTIVE_STATES:
            return ActivityResult(PollOutcome.UNCHANGED)
        committed = await self.commits.commit_activity(
            candidate, observed, scope.generation
        )
        return ActivityResult.from_commit(committed)

    async def enrich_recency(
        self, candidate: enrichment_candidates.RecencyCandidate
    ) -> int | None:
        """Read and commit one peer's history metadata.

        Returns
        -------
        int or None
            One for a commit, zero for absent evidence and None for an ownership
            refusal. For example, an empty history still carries verified metadata.
        """
        scope = self.scope
        result = await scope.reads.lookup(
            candidate.session_id,
            scope.projection,
            lambda ports: ports.recency,
            show=True,
        )
        if (
            result.status not in {ReadStatus.AVAILABLE, ReadStatus.EMPTY}
            or result.value is None
        ):
            return 0
        return await self.commits.commit_recency(
            candidate, result.value, scope.generation
        )
