"""Report bounded stale-active sweep outcomes without retaining identities."""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.stale_active_read import ReadRejectionReason

LOGGER = diagnostics.get_logger("ishiban.stale_active_reconciler")


@dc.dataclass(slots=True)
class SweepOutcomes:
    """Fixed aggregate counts for one completed stale-active sweep."""

    unavailable: int = 0
    ineligible: int = 0
    not_synced: int = 0
    catalogue_changed: int = 0
    rejected: int = 0
    committed: int = 0

    def record_read_rejection(self, reason: ReadRejectionReason) -> None:
        """Count one classified read without retaining its session identity."""
        match reason:
            case "ineligible":
                self.ineligible += 1
            case "unavailable":
                self.unavailable += 1
            case "not_synced":
                self.not_synced += 1


def log_sweep(
    candidates: int,
    outcomes: SweepOutcomes,
    started_at: float,
    clock: cabc.Callable[[], float],
) -> None:
    """Emit one identity-free summary using the injected monotonic clock."""
    elapsed_ms = max(0, int((clock() - started_at) * 1000))
    LOGGER.info(
        f"operation=stale_active_reconcile candidates={candidates} "
        f"committed={outcomes.committed} unavailable={outcomes.unavailable} "
        f"ineligible={outcomes.ineligible} not_synced={outcomes.not_synced} "
        f"catalogue_changed={outcomes.catalogue_changed} "
        f"rejected={outcomes.rejected} elapsed_ms={elapsed_ms}"
    )
