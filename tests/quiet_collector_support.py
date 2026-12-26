"""Run a whole collector's quiet-session queue on a virtual clock in tests.

``ishiban.collector_polls`` owns the queue. Use ``quiet_poll_support`` to ask
one service about a session without it.
"""

import typing as typ
from unittest import mock

from quiet_poll_support import HorizonError, VirtualTime

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_polls import PollGeneration

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.domain import CatalogueEntry
    from ishiban.quiet_polls import QuietScan
    from ishiban.session_reads import GenerationReads
    from ishiban.storage import Store


def poll_generation(
    collector: Collector, scope: GenerationReads | None
) -> PollGeneration:
    """Offer the collector's own readers, with accepted native updates.

    Returns
    -------
    PollGeneration
        Ready for ``CollectorPolls.run``.
    """
    return PollGeneration(
        number=collector.generation,
        persist_native=mock.AsyncMock(return_value=True),
        readers=collector._observer.readers,
        scope=scope,
    )


async def poll_to_horizon(
    collector: Collector, scope: GenerationReads | None = None
) -> None:
    """Run a collector's queue until its ``pacer_until`` clock ends it."""
    try:
        await collector.polls.run(poll_generation(collector, scope))
    except HorizonError:
        return


async def scan_and_poll(
    store: Store, executable: pathlib.Path, entry: CatalogueEntry, *, horizon: float
) -> QuietScan:
    """Start one more collector on a journal and run its queue for a while.

    The journal must still be in its first generation.

    Returns
    -------
    QuietScan
        What the collector saw before its first poll.
    """
    collector = Collector.primary(
        store,
        "w1",
        options=CollectorOptions(
            github=False,
            executable=str(executable),
            poll_pacer=VirtualTime().pacer_until(horizon),
        ),
    )
    collector.generation = 1
    collector.live_background.note_catalogue({entry.session_id: entry})
    scan = await collector.polls.scan(collector.generation)
    await poll_to_horizon(collector)
    return scan
