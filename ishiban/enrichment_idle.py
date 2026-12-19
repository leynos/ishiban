"""Resolve orphaned active observations with typed confirmed-idle outcomes.

Collector enrichment may read a persisted active turn while the latest
catalogue row reports the session idle. ``IdleContradictionPolicy`` decides
whether to request a bounded ``lody session status`` confirmation for that
contradiction, accept a confirmed idle or active answer, or defer the
candidate when the status probe fails.

The pure reconciliation rules live in
``ishiban.enrichment_candidates.reconcile_idle_contradiction``; the typed
outcome comes from ``ishiban.session_status``. This module owns only the
orchestration between them: a failed or unavailable outcome returns ``None``
so ``ishiban.enrichment_sweep`` leaves the candidate eligible for a later
sweep and never journals unverified evidence.
"""

import dataclasses as dc
import typing as typ

from ishiban.enrichment_candidates import (
    UnknownActivityCandidate,
    reconcile_idle_contradiction,
)
from ishiban.runtime_evidence import STALE_ACTIVE_STATES

if typ.TYPE_CHECKING:
    from ishiban.domain import ObservedSession
    from ishiban.stale_active_reconciler import IdleStatusReader


@dc.dataclass(frozen=True, slots=True)
class IdleContradictionPolicy:
    """Confirm or defer an orphaned active observation using idle status."""

    idle_status: IdleStatusReader

    async def resolve(
        self,
        candidate: UnknownActivityCandidate,
        observed: ObservedSession,
    ) -> ObservedSession | None:
        """Reconcile one candidate's activity observation or defer it.

        For example, an unavailable status outcome returns ``None`` so the
        unknown projection stays eligible for a later sweep.

        Returns
        -------
        ObservedSession or None
            Reconciled or unchanged observation, or ``None`` when confirmation
            failed and the candidate must remain retryable.
        """
        if not (candidate.catalogue_idle and observed.state in STALE_ACTIVE_STATES):
            return observed
        outcome = await self.idle_status(candidate.session_id)
        is_idle = outcome.is_idle
        if outcome.failure_category is not None or is_idle is None:
            return None
        return reconcile_idle_contradiction(observed, is_confirmed_idle=is_idle)
