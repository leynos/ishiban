"""Wait briefly for the automation and schedule lists' next Lody slot.

The collector asks for these small lists once in each catalogue refresh. A
refused request would be forgotten until the next refresh, while checks on quiet
sessions ask every ten seconds and take nearly every slot. ``Turns`` therefore
waits for the slot and holds those checks back meanwhile.

Use it only for work in ``ishiban.lody_allowance.PRIORITY``. Bounded, rare and
small operations can go first. Anything else would starve the other checks.
"""

import asyncio
import dataclasses as dc
import typing as typ

from ishiban.lody_admission import ACTIVE, DeferredError
from ishiban.lody_budget import Lane

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.lody_admission import Admission

POLL_SECONDS = 1.0
# Both lists share this wait. The refresh that contains it has two minutes.
MAX_WAIT_SECONDS = 40.0


@dc.dataclass(slots=True)
class Turns:
    """Run one refresh's lists in order, each in its own slot.

    For example, the schedule list waits for the spacing after the automation
    list, instead of being refused because that list is running.
    """

    sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep
    _waited: float = dc.field(default=0.0, init=False)
    _order: asyncio.Lock = dc.field(default_factory=asyncio.Lock, init=False)

    async def read[T](
        self, name: str, operation: cabc.Callable[[], cabc.Awaitable[T]]
    ) -> T:
        """Run ``operation`` once its slot is free or the wait is used up.

        The operation still passes admission, which can refuse it. Without a
        shared budget it starts at once.

        Returns
        -------
        T
            The operation's own result.
        """
        admission = ACTIVE.get()
        if admission is None:
            return await operation()
        async with self._order:
            await self._wait(admission, Lane(name))
            return await operation()

    async def _wait(self, admission: Admission, lane: Lane) -> None:
        """Renew the claim until nothing but the operation itself is left."""
        while self._waited < MAX_WAIT_SECONDS:
            try:
                is_waiting = await admission.apply(
                    lambda state: state.claim(lane, admission.clock())
                )
            except DeferredError:
                # The operation meets the same unreadable file and reports it.
                return
            if not is_waiting:
                return
            self._waited += POLL_SECONDS
            await self.sleep(POLL_SECONDS)
