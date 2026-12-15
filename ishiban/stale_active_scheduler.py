"""Pace stale-active sweeps and retry neutral storage unavailability."""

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
