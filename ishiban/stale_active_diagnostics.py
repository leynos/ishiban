"""Report bounded stale-active sweep outcomes without retaining identities."""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.stale_active_read import ReadRejectionReason
    from ishiban.storage.stale_reconciliation import ReconcileRejectionReason

LOGGER = diagnostics.get_logger("ishiban.stale_active_reconciler")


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
        """Count one classified read without retaining its session identity.

        Parameters
        ----------
        reason : ReadRejectionReason
            The fixed reason a targeted read was rejected. One of
            ``"unavailable"``, ``"ineligible"`` or ``"not_synced"``.
        """
        match reason:
            case "ineligible":
                self.ineligible += 1
            case "unavailable":
                self.unavailable += 1
            case "not_synced":
                self.not_synced += 1

    def record_write_rejection(self, reason: ReconcileRejectionReason) -> None:
        """Count one guarded store rejection without retaining its identity.

        The ``rejected`` total is incremented for every reason, and the matching
        per-reason counter is incremented alongside it.

        Parameters
        ----------
        reason : ReconcileRejectionReason
            The fixed reason a guarded write was declined. One of
            ``"missing"``, ``"not_stale"`` or ``"refused_preserved_evidence"``.
        """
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

    Parameters
    ----------
    candidates : int
        The number of candidates selected for this sweep.
    outcomes : SweepOutcomes
        The fixed aggregate counters accumulated during the sweep.
    started_at : float
        The monotonic time, in seconds, when the sweep started. It must come
        from the same clock as ``clock`` so the elapsed interval is meaningful.
    clock : collections.abc.Callable
        A zero-argument monotonic clock, in seconds, matching ``started_at``.
    """
    elapsed_ms = max(0, int((clock() - started_at) * 1000))
    LOGGER.info(
        f"operation=stale_active_reconcile candidates={candidates} "
        f"committed={outcomes.committed} unavailable={outcomes.unavailable} "
        f"ineligible={outcomes.ineligible} not_synced={outcomes.not_synced} "
        f"catalogue_changed={outcomes.catalogue_changed} "
        f"rejected={outcomes.rejected} missing={outcomes.missing} "
        f"not_stale={outcomes.not_stale} "
        f"refused_preserved_evidence={outcomes.refused_preserved_evidence} "
        f"aborted={outcomes.aborted} elapsed_ms={elapsed_ms}"
    )
