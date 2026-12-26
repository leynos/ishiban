"""Divide one collector's Lody process permits between its sources.

``ishiban.collector_wiring`` calls ``source_budgets`` once for each collector.
Each source with a targeted reader gets a reserved share, so one busy source
cannot hold every permit while another waits.
"""

import asyncio
import typing as typ

from ishiban.activity_enrichment import COLLECTOR_LODY_CONCURRENCY
from ishiban.session_registry import LEGACY_PROVIDER

if typ.TYPE_CHECKING:
    from ishiban.collector_wiring import CollectorOptions


class _SourceAdmission(asyncio.BoundedSemaphore):
    """Enter a source's reserved share before joining the global read queue."""

    def __init__(self, capacity: int, shared: asyncio.Semaphore) -> None:
        """Use one permit lifetime for both limits, including shielded loads."""
        super().__init__(capacity)
        self._shared = shared

    async def acquire(self) -> typ.Literal[True]:
        """Return local capacity if a deadline interrupts the shared wait.

        Returns
        -------
        bool
            True once both permits belong to the caller.
        """
        await super().acquire()
        try:
            await self._shared.acquire()
        except BaseException:
            super().release()
            raise
        return True

    def release(self) -> None:
        """Return both slots together after the final reader has stopped."""
        super().release()
        self._shared.release()


def _targeted_instances(options: CollectorOptions) -> tuple[str, ...]:
    """Count attached and retained readers that can use targeted slots.

    Returns
    -------
    tuple of str
        For example, a catalogue-only source needs no reserved capacity.
    """
    instances = {} if options.source_ports is not None else {LEGACY_PROVIDER: None}
    attached = {
        item.instance: item.upstream_workspace
        for item in options.supervision.additional_sources
    }
    for (instance, workspace), ports in options.provider_readers.items():
        if (
            instance == LEGACY_PROVIDER
            or attached.get(instance, workspace) != workspace
        ):
            continue
        if any(
            read is not None
            for read in (ports.activity, ports.recency, ports.background)
        ):
            instances[instance] = None
    return tuple(instances)


def source_budgets(
    options: CollectorOptions, shared: asyncio.Semaphore
) -> dict[str, asyncio.Semaphore]:
    """Reserve a fair share without making an individual reader queue globally.

    Returns
    -------
    dict of str to asyncio.Semaphore
        For example, two observers each reserve two of four slots. More
        retained owners than slots each admit one request to the shared queue.
    """
    instances = _targeted_instances(options)
    if len(instances) <= 1:
        return dict.fromkeys(instances, shared)
    quota, extra = divmod(COLLECTOR_LODY_CONCURRENCY, len(instances))
    return {
        instance: _SourceAdmission(max(1, quota + int(index < extra)), shared)
        for index, instance in enumerate(instances)
    }
