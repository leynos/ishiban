"""Hold back collector-initiated Lody reads so that they cannot burst.

``ReadPacer`` admits one read at a time, leaves ``READ_INTERVAL_SECONDS``
between the end of one and the start of the next, and admits none during a
pause. It counts from the end because an admitted read can still queue for a
shared process permit. Counting from its admission would let the next process
start right behind it. A slow upstream also lengthens the pace by itself.

Create one for each collector process and keep it across
observer generations: a pacer that restarted with the observer would
let every reconnect begin with an immediate read. ``ishiban.quiet_polls`` and
the idle confirmation inside a poll share it, because each of them starts its
own CLI process.
"""

import asyncio
import dataclasses as dc
import time
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

READ_INTERVAL_SECONDS = 10.0


@dc.dataclass(slots=True)
class ReadPacer:
    """Admit read starts at a fixed pace on an injected monotonic clock.

    The first read also waits one interval, so a process that restarts in a
    loop cannot start reads faster than one that keeps running. A pause is not
    stored. After a restart, the next rate-limit report begins a new one.

    >>> pacer = ReadPacer(clock=lambda: 0.0)
    >>> pacer.try_start()
    False
    """

    clock: cabc.Callable[[], float] = time.monotonic
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep
    # Hold this from admission through completion, including follow-on reads.
    # A slow permit wait can otherwise outlast the next provider's interval.
    poll_lock: asyncio.Lock = dc.field(default_factory=asyncio.Lock, init=False)
    _ready_at: float = dc.field(init=False)
    _paused_until: float = dc.field(init=False)

    def __post_init__(self) -> None:
        """Count the process start as the previous read."""
        now = self.clock()
        self._ready_at = now + READ_INTERVAL_SECONDS
        self._paused_until = now

    @property
    def is_paused(self) -> bool:
        """Whether a reported rate limit still holds back every read.

        Returns
        -------
        bool
            False once the pause has run out.
        """
        return self.clock() < self._paused_until

    def try_start(self) -> bool:
        """Claim the current slot if the interval and any pause have passed.

        Returns
        -------
        bool
            True when the caller must start exactly one read now.
        """
        now = self.clock()
        if now < max(self._ready_at, self._paused_until):
            return False
        self._ready_at = now + READ_INTERVAL_SECONDS
        return True

    def finish(self) -> None:
        """Start the interval again when an admitted read has ended.

        Call this on every exit, because a cancelled read may have started its
        process late.
        """
        self._ready_at = self.clock() + READ_INTERVAL_SECONDS

    async def wait_ready(self) -> None:
        """Wait until a read could start, without claiming the slot.

        A pause that begins during the wait extends it.
        """
        while (delay := max(self._ready_at, self._paused_until) - self.clock()) > 0:
            await self.sleep(delay)

    async def follow_on(self) -> None:
        """End the current read and wait to be admitted for one more.

        For example, an observation that contradicts the catalogue needs a
        second CLI read before its poll can finish.
        """
        self.finish()
        await self.wait_ready()
        while not self.try_start():
            await self.wait_ready()

    def pause(self, seconds: float) -> bool:
        """Admit no read for ``seconds``, extending any pause in progress.

        Returns
        -------
        bool
            True when this call began a pause rather than extending one.
        """
        now = self.clock()
        is_new = self._paused_until <= now
        self._paused_until = max(self._paused_until, now + seconds)
        return is_new
