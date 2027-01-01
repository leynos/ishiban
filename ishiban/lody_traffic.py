"""Measure what one admitted Lody command receives, from outside its process.

``measured`` watches the child that ``ishiban.commands`` starts inside the
block. The optional allowance then charges the real amount instead of an
estimate. Measuring is best effort: any failure leaves the estimate in place
and never affects the command.
"""

import asyncio
import contextlib
import dataclasses as dc
import typing as typ

from ishiban.commands import ON_CHILD
from ishiban.tcp_counters import Received, TcpCounters

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# Lody opens about a dozen connections in a check and reuses few of them. Each
# lasts long enough to be seen at this interval.
LOOK_SECONDS = 0.1
# The kernel normally announces a killed child's connections within a few
# milliseconds. Do not hold the shared lease for a lost announcement.
SETTLE_SECONDS = 1.0


_UNSEEN = Received(0, is_final=False)


@dc.dataclass(slots=True)
class Traffic:
    """What one command received, filled in when its measurement ends."""

    received: Received = _UNSEEN


@dc.dataclass(slots=True)
class _Watch:
    """Own the looks at one child. Only one look runs at a time."""

    counters: TcpCounters
    stopping: asyncio.Event = dc.field(default_factory=asyncio.Event)
    looks: asyncio.Task[None] | None = None

    def follow(self, pid: int) -> None:
        """Begin to look at the child that has just started."""
        if self.looks is None:
            self.looks = asyncio.create_task(self._look(pid))

    async def _look(self, pid: int) -> None:
        """Look until told to stop, so that no thread outlives the watch."""
        while not self.stopping.is_set():
            await asyncio.to_thread(self.counters.look, pid)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.stopping.wait(), LOOK_SECONDS)

    async def settle(self) -> Received:
        """Stop looking, then wait briefly for the last connections to close.

        Returns
        -------
        Received
            Not final when a look failed or an announcement never arrived.
        """
        self.stopping.set()
        if self.looks is None:
            return self.counters.received
        failure, *_ = await asyncio.gather(self.looks, return_exceptions=True)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(SETTLE_SECONDS):
                self.counters.drain()
                while self.counters.is_waiting:
                    await asyncio.sleep(LOOK_SECONDS / 2)
                    self.counters.drain()
        received = self.counters.received
        return received._replace(is_final=received.is_final and failure is None)


@contextlib.asynccontextmanager
async def measured(
    traffic: Traffic, counters: cabc.Callable[[], TcpCounters] = TcpCounters
) -> cabc.AsyncIterator[None]:
    """Fill in ``traffic`` with what a child started in this block receives.

    Yields
    ------
    None
        On a system without the kernel interface, the block runs unmeasured.
    """
    try:
        opened = counters()
    except OSError:
        yield
        return
    watch = _Watch(opened)
    try:
        with ON_CHILD.set(watch.follow):
            yield
    finally:
        try:
            traffic.received = await watch.settle()
        finally:
            opened.close()
