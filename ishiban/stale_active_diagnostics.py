"""Report bounded stale-active sweep outcomes without retaining identities."""

import dataclasses as dc
import logging
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.stale_active_read import ReadRejectionReason
    from ishiban.storage.stale_reconciliation import ReconcileRejectionReason

LOGGER = logging.getLogger("ishiban.stale_active_reconciler")


@dc.dataclass(slots=True)
class SweepOutcomes:
    """Fixed aggregate counts for one completed stale-active sweep."""

    unavailable: int = 0
    ineligible: int = 0
    not_synced: int = 0
    catalogue_changed: int = 0
    rejected: int = 0
    missing: int = 0
    not_stale: int = 0
    refused_preserved_evidence: int = 0
    committed: int = 0
    aborted: bool = False

    def record_read_rejection(self, reason: ReadRejectionReason) -> None:
        """Count one classified read without retaining its session identity."""
        match reason:
            case "ineligible":
                self.ineligible += 1
            case "unavailable":
                self.unavailable += 1
            case "not_synced":
                self.not_synced += 1

    def record_write_rejection(self, reason: ReconcileRejectionReason) -> None:
        """Count one guarded store rejection without retaining its identity."""
        self.rejected += 1
        match reason:
            case "missing":
                self.missing += 1
            case "not_stale":
                self.not_stale += 1
            case "refused_preserved_evidence":
                self.refused_preserved_evidence += 1


def log_sweep(
    candidates: int,
    outcomes: SweepOutcomes,
    started_at: float,
    clock: cabc.Callable[[], float],
) -> None:
    """Emit one identity-free summary using the injected monotonic clock.

    ``SweepOutcomes.aborted`` marks a pass that raised before it could finish,
    so an incomplete summary is distinguishable from a clean empty sweep.
    """
    elapsed_ms = max(0, int((clock() - started_at) * 1000))
    LOGGER.info(
        "operation=stale_active_reconcile candidates=%d committed=%d "
        "unavailable=%d ineligible=%d not_synced=%d catalogue_changed=%d "
        "rejected=%d missing=%d not_stale=%d refused_preserved_evidence=%d "
        "aborted=%s elapsed_ms=%d",
        candidates,
        outcomes.committed,
        outcomes.unavailable,
        outcomes.ineligible,
        outcomes.not_synced,
        outcomes.catalogue_changed,
        outcomes.rejected,
        outcomes.missing,
        outcomes.not_stale,
        outcomes.refused_preserved_evidence,
        outcomes.aborted,
        elapsed_ms,
    )
