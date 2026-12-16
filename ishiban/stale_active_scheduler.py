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
"""

import dataclasses as dc
import logging
import typing as typ

from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

LOGGER = logging.getLogger(__name__)
STALE_ACTIVE_SWEEP_INTERVAL_SECONDS = 60.0


@dc.dataclass(slots=True)
class StaleActiveScheduler:
    """Own the periodic loop while a reconciler owns candidate publication."""

    sweep: cabc.Callable[[], cabc.Awaitable[int]]
    sleep: cabc.Callable[[float], cabc.Awaitable[None]]

    async def run(self) -> None:
        """Retry storage outages and propagate cancellation to the owner.

        For example, one unavailable snapshot delays the next sweep for 60
        seconds without clearing the latest valid catalogue.
        """
        while True:
            try:
                await self.sweep()
            except StorageUnavailableError:
                LOGGER.warning(
                    "Stale-active reconciliation storage unavailable; retrying."
                )
            await self.sleep(STALE_ACTIVE_SWEEP_INTERVAL_SECONDS)
