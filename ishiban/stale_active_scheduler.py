"""Pace repeated stale-active sweeps and retry transient storage outages.

A sweep is one bounded pass in which ``StaleActiveReconciler`` selects up to a
fixed page of candidates, reads their persisted state and commits any verified
outcome. ``StaleActiveScheduler`` owns the loop around that work: it waits for
the first catalogue, awaits the ``sweep`` callback that the reconciler supplies,
waits the configured interval, and repeats. Its ``CatalogueSignal`` shortens
that wait when the reconciler reports a new catalogue.

Neutral storage unavailability means the database could not be reached for this
pass, which is not a defect in the reconciliation itself. The scheduler catches
only ``StorageUnavailableError``, logs one fixed warning and retries on the next
interval, so a transient outage never advances a projection or aborts the
worker.

Any other exception is a defect. The scheduler lets it propagate to the owning
task, whose `observed_task` callback records exactly one fixed ERROR naming only
the task label and exception class before the reaper collects it. The message
never carries a session, workspace or exception text.
"""

import asyncio
import contextlib
import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.collector_retry import RetryingSweep
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

LOGGER = diagnostics.get_logger("ishiban.stale_active_scheduler")
STALE_ACTIVE_SWEEP_INTERVAL_SECONDS = 60.0


class CatalogueSignal(asyncio.Event):
    """Wake one scheduler when a catalogue is published.

    The scheduler clears the signal as each sweep starts, so a catalogue
    published during that sweep still ends the next pause. For example,
    ``set`` followed by ``pause(60.0)`` returns at once.
    """

    async def pause(self, delay: float) -> None:
        """Wait up to ``delay`` seconds, returning early on a publication."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.wait(), timeout=delay)


@dc.dataclass(slots=True)
class StaleActiveScheduler:
    """Own when one reconciler sweeps, while that reconciler owns what it reads.

    Give each reconciler its own scheduler. The reconciler sets ``published`` for
    each new catalogue, and clears it when its worker ends so that the next
    ``run`` waits for a later one. ``sleep`` replaces the pause between
    sweeps, for example in a test that must control time. A replacement does not
    end early on a publication.
    """

    sleep: cabc.Callable[[float], cabc.Awaitable[None]] | None = None
    published: CatalogueSignal = dc.field(default_factory=CatalogueSignal, init=False)

    async def run(self, sweep: cabc.Callable[[], cabc.Awaitable[int]]) -> None:
        """Retry storage outages and propagate an unexpected defect.

        For example, one unavailable snapshot delays the next sweep for 60
        seconds without clearing the latest valid catalogue. A non-storage
        defect is not logged here: it propagates to the owning task's
        done-callback, which records exactly one fixed reason before the reaper
        collects the task.
        """

        async def sweep_latest() -> int:
            """Clear the signal first, so that a publication mid-sweep is kept.

            Returns
            -------
            int
                The sweep's own count.
            """
            self.published.clear()
            return await sweep()

        await self.published.wait()
        await RetryingSweep(
            sweep_latest,
            self.sleep or self.published.pause,
            interval_seconds=STALE_ACTIVE_SWEEP_INTERVAL_SECONDS,
            retry_exception=StorageUnavailableError,
            logger=LOGGER,
            retry_warning="Stale-active reconciliation storage unavailable; retrying.",
        ).run()
