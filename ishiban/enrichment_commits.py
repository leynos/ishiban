"""Dispatch guarded quiet enrichment commits through the shared write owner.

``ishiban.enrichment_sweep`` builds activity and recency evidence, then calls
``EnrichmentCommitDispatcher`` to translate each verified result into the
storage command that validates watermarks and private fences. Activity writes
go through ``ishiban.storage.enrichment_writer.enrich_unknown_activity`` with
an envelope built by ``ishiban.enrichment_envelopes.build_targeted_envelope``;
recency writes go through ``record_session_recency``.

This module owns dispatch and envelope construction only. Store calls cross
``ishiban.storage.collector_boundary.storage_call`` so retryable database
faults surface as ``StorageUnavailableError``. The guarded writers own
transaction locking and commit state and return typed ``EnrichmentResult``
outcomes: only ``EnrichmentCommitted`` counts as a new commit. Deduplicated,
declined, or superseded-generation results return ``0`` without advancing a
collector count. Invalid envelopes still raise at the writer boundary.
"""

import dataclasses as dc
import typing as typ

from ishiban.enrichment_envelopes import ReconcileStamp, build_targeted_envelope
from ishiban.runtime_evidence import RecencyUpdate
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.enrichment_writer import (
    EnrichmentCommitted,
    EnrichmentDeclined,
    EnrichmentResult,
    WatermarkObservation,
    enrich_unknown_activity,
    record_session_recency,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import storage
    from ishiban.domain import ObservedSession
    from ishiban.enrichment_candidates import (
        RecencyCandidate,
        UnknownActivityCandidate,
    )
    from ishiban.session_show import SessionShowMetadata


@dc.dataclass(frozen=True, slots=True)
class EnrichmentCommitDispatcher:
    """Translate verified observations into one guarded enrichment command."""

    store: storage.Store
    clock_ms: cabc.Callable[[], int]

    async def commit_activity(
        self,
        candidate: UnknownActivityCandidate,
        observed: ObservedSession,
        generation: int,
    ) -> int | None:
        """Commit one verified activity observation under its captured fences.

        Returns
        -------
        int or None
            Return ``None`` for foreign owners, 1 for commits and 0 otherwise.
        """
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
        result = await storage_call(
            enrich_unknown_activity(
                self.store.enrichment,
                WatermarkObservation(
                    envelope=envelope,
                    generation=generation,
                    expected_activity_event_id=candidate.expected_activity_event_id,
                    expected_enrichment_fence_id=candidate.expected_enrichment_fence_id,
                ),
            )
        )
        return _commit_count(result)

    async def commit_recency(
        self,
        candidate: RecencyCandidate,
        metadata: SessionShowMetadata,
        generation: int,
    ) -> int | None:
        """Commit one verified family-member recency projection.

        Returns
        -------
        int or None
            Return ``None`` for foreign owners, 1 for commits and 0 otherwise.
        """
        result = await storage_call(
            record_session_recency(
                self.store.enrichment,
                RecencyUpdate(
                    session_id=candidate.session_id,
                    latest_history_at=metadata.latest_history_at,
                    expected_activity_event_id=candidate.expected_activity_event_id,
                    generation=generation,
                    message_at=candidate.last_message_at,
                    expected_enrichment_fence_id=candidate.expected_enrichment_fence_id,
                    expected_stored_message_time_null=candidate.expected_stored_message_time_null,
                    expected_message_evidence_revision=candidate.expected_message_evidence_revision,
                ),
            )
        )
        return _commit_count(result)


def _commit_count(result: EnrichmentResult) -> int | None:
    """Separate ownership refusals from harmless duplicate deliveries.

    Returns
    -------
    int or None
        For example, a replay counts zero, but a retired owner yields None.
    """
    if isinstance(result, EnrichmentDeclined) and result.reason == "foreign_owner":
        return None
    return int(isinstance(result, EnrichmentCommitted))
