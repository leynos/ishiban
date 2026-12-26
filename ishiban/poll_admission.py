"""Check a quiet-session poll again at the moment it could start a process.

A poll is chosen first and only then waits for a shared process permit. During
that wait the observer can report a rate limit, or the session can be archived.
``AdmissionSemaphore`` therefore runs the current poll's check after it gains a
permit and before the caller starts a process.

``ishiban.quiet_polls`` sets the check with ``poll_admission``. Tasks that a
reader starts inherit it, so a cached or shielded read is covered too. Family
recency and other reads share the same permits, set no check and are unaffected.
"""

import asyncio
import contextlib
import contextvars
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    type AdmissionCheck = cabc.Callable[[], cabc.Awaitable[None]]

_CHECK = contextvars.ContextVar["AdmissionCheck | None"]("poll_admission", default=None)


class PollDeclinedError(Exception):
    """A poll lost its reason to read while it waited for a permit."""


@contextlib.contextmanager
def poll_admission(check: AdmissionCheck) -> cabc.Iterator[None]:
    """Apply ``check`` to every process permit that this poll acquires.

    ``check`` raises ``PollDeclinedError`` to stop the read.

    Yields
    ------
    None
        For example, a poll's second CLI read is checked again.
    """
    with _CHECK.set(check):
        yield


class AdmissionSemaphore(asyncio.Semaphore):
    """Limit concurrent processes, and let a poll reconsider before it starts one.

    >>> async def first_permit() -> bool:
    ...     return await AdmissionSemaphore(1).acquire()
    >>> asyncio.run(first_permit())
    True
    """

    async def acquire(self) -> typ.Literal[True]:
        """Take a permit, returning it if the poll's check declines.

        Returns
        -------
        bool
            True once the caller may start its process.
        """
        await super().acquire()
        check = _CHECK.get()
        if check is not None:
            try:
                await check()
            except BaseException:
                self.release()
                raise
        return True
