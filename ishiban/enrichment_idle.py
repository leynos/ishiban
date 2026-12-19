"""Resolve orphaned active observations with typed confirmed-idle outcomes.

Collector enrichment and stale-active reconciliation both read a persisted
active turn while the latest catalogue row reports the session idle.
``IdleContradictionPolicy`` owns the shared decision: request a bounded
``lody session status`` confirmation, accept a confirmed idle or active
answer, or defer the observation when the status probe could not answer.

The pure reconciliation rule lives in
``ishiban.enrichment_candidates.reconcile_idle_contradiction``; the typed
domain outcome and reader port live in ``ishiban.domain`` and are produced by
``ishiban.session_status``. This module owns only orchestration: a failed or
unavailable outcome returns ``None`` so callers leave the candidate eligible
for a later sweep and never journal unverified evidence.
"""

import dataclasses as dc
import typing as typ

from ishiban.enrichment_candidates import (
    UnknownActivityCandidate,
    reconcile_idle_contradiction,
)
from ishiban.runtime_evidence import STALE_ACTIVE_STATES

if typ.TYPE_CHECKING:
    from ishiban.domain import IdleStatusReader, ObservedSession


@dc.dataclass(frozen=True, slots=True)
class IdleContradictionPolicy:
    """Confirm or defer an orphaned active observation using idle status."""

    idle_status: IdleStatusReader

    async def resolve_active(
        self,
        session_id: str,
        observed: ObservedSession,
    ) -> ObservedSession | None:
        """Confirm or defer one active-state observation.

        For example, an unavailable status outcome returns ``None`` so the
        projection stays eligible for a later sweep.

        Returns
        -------
        ObservedSession or None
            Reconciled or unchanged observation, or ``None`` when confirmation
            failed and the candidate must remain retryable.
        """
        if observed.state not in STALE_ACTIVE_STATES:
            return observed
        outcome = await self.idle_status(session_id)
        is_idle = outcome.is_idle
        if outcome.failure_category is not None or is_idle is None:
            return None
        return reconcile_idle_contradiction(observed, is_confirmed_idle=is_idle)

    async def resolve(
        self,
        candidate: UnknownActivityCandidate,
        observed: ObservedSession,
    ) -> ObservedSession | None:
        """Reconcile one unknown-activity candidate's observation or defer it.

        For example, a candidate whose catalogue row is not idle skips the
        status probe and returns its observation unchanged.

        Returns
        -------
        ObservedSession or None
            Reconciled or unchanged observation, or ``None`` when confirmation
            failed and the candidate must remain retryable.
        """
        if not candidate.catalogue_idle:
            return observed
        return await self.resolve_active(candidate.session_id, observed)
