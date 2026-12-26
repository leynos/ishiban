"""Admit a reader through its own limit and a limit that it shares.

``ishiban.source_budgets`` uses this to reserve a share for each source, and
``ishiban.poll_admission`` to check a poll again once it holds a permit. Reuse
it for any limit that nests inside another, so one release returns both.
"""

import asyncio
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    type AdmissionCheck = cabc.Callable[[], cabc.Awaitable[None]]


async def _admit_all() -> None:
    """Accept every caller, for a limit without a check of its own."""


class SharedAdmission(asyncio.BoundedSemaphore):
    """Take a local slot, then a shared permit, and run a last check.

    >>> async def is_shared_limit_used() -> bool:
    ...     shared = asyncio.Semaphore(1)
    ...     async with SharedAdmission(1, shared):
    ...         return shared.locked()
    >>> asyncio.run(is_shared_limit_used())
    True
    """

    def __init__(
        self,
        capacity: int,
        shared: asyncio.Semaphore,
        check: AdmissionCheck = _admit_all,
    ) -> None:
        """Use one permit lifetime for both limits, including shielded loads."""
        super().__init__(capacity)
        self.shared = shared
        self._check = check

    async def acquire(self) -> typ.Literal[True]:
        """Take both permits, or neither.

        An interrupted wait and an exception from the check both return what
        was taken. The exception reaches the caller, which must not start its
        work. For a poll it is ``PollDeclinedError``.

        Returns
        -------
        bool
            True once both permits belong to the caller.
        """
        await super().acquire()
        try:
            await self.shared.acquire()
        except BaseException:
            super().release()
            raise
        try:
            await self._check()
        except BaseException:
            self.release()
            raise
        return True

    def release(self) -> None:
        """Return both slots together after the final reader has stopped."""
        super().release()
        self.shared.release()
