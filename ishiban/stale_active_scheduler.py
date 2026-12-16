"""Pace repeated stale-active sweeps and retry transient storage outages.

A sweep is one bounded pass in which ``StaleActiveReconciler`` selects up to a
fixed page of candidates, reads their persisted state and commits any verified
outcome. ``StaleActiveScheduler.run`` owns the loop around that work: it
awaits the ``sweep`` callback the reconciler supplies, waits the configured
interval, and repeats.

Neutral storage unavailability means the database could not be reached for this
pass, which is not a defect in the reconciliation itself. The scheduler catches
only ``StorageUnavailableError``, logs one fixed warning and retries on the next
interval, so a transient outage never advances a projection or aborts the
worker.

Any other exception is a defect, so the scheduler logs exactly one fixed ERROR
record naming only the exception class and re-raises, letting the worker end
and its owner reap it. The message never carries a session, workspace or
exception text.
"""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

LOGGER = diagnostics.get_logger("ishiban.stale_active_scheduler")
STALE_ACTIVE_SWEEP_INTERVAL_SECONDS = 60.0


@dc.dataclass(slots=True)
class StaleActiveScheduler:
    """Own the periodic loop while a reconciler owns candidate publication."""

    sweep: cabc.Callable[[], cabc.Awaitable[int]]
    sleep: cabc.Callable[[float], cabc.Awaitable[None]]

    async def run(self) -> None:
        """Retry storage outages and stop loudly on an unexpected defect.

        For example, one unavailable snapshot delays the next sweep for 60
        seconds without clearing the latest valid catalogue. A non-storage
        defect is logged once and re-raised to end the worker.
        """
        while True:
            try:
                await self.sweep()
            except StorageUnavailableError:
                LOGGER.warning(
                    "Stale-active reconciliation storage unavailable; retrying."
                )
            except Exception as error:
                _log_aborted(type(error).__name__)
                raise
            await self.sleep(STALE_ACTIVE_SWEEP_INTERVAL_SECONDS)


def _log_aborted(error_class: str) -> None:
    """Record one fixed, identity-free reason for an aborted sweep."""
    LOGGER.error(
        f"operation=stale_active_reconcile outcome=aborted error_class={error_class}"
    )
