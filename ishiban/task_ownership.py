"""Start and reap asyncio tasks for collectors, response streams and metadata.

``run_bounded_workers`` processes items in order with a fixed concurrency cap.
It reaps its tasks through ``cancel_and_reap`` in a finally block.
"""

import asyncio
import collections
import contextlib
import contextvars
import dataclasses as dc
import typing as typ

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# ``observed_task`` currently reports only for the collector's auxiliary sweep
# task, so it shares the already-governed collector logger rather than claiming
# a new one. A future non-collector caller must pass its own governed logger.
LOGGER = diagnostics.get_logger("ishiban.collector")


def cancellation_pending() -> bool:
    """Check whether cancellation is still owed after adapter teardown failed.

    Returns
    -------
    bool
        For example, an observer can prioritize shutdown over a transport error.
    """
    task = asyncio.current_task()
    return task is not None and bool(task.cancelling())


def source_tasks(
    refresh: cabc.Coroutine[object, object, None],
    native: cabc.Coroutine[object, object, None],
) -> list[asyncio.Task[None]]:
    """Start the refresh and live-sweep tasks one observer generation owns.

    The caller keeps ownership: every returned task must be reaped with
    ``cancel_and_reap`` when the generation ends. Starting them only after
    ``ready`` is the collector's decision, not this helper's.

    Returns
    -------
    list[asyncio.Task[None]]
        The refresh task, then the live-sweep task.
    """
    return [asyncio.create_task(refresh), asyncio.create_task(native)]


def observed_task(
    coroutine: cabc.Coroutine[object, object, None], name: str
) -> asyncio.Task[None]:
    """Start one auxiliary task that logs its own unexpected failure.

    ``cancel_and_reap`` gathers with ``return_exceptions=True``, which would
    otherwise discard a non-cancellation error from an auxiliary worker. The
    done-callback records one fixed, identity-free reason before the reaper
    collects the task.

    Returns
    -------
    asyncio.Task[None]
        The started task, to be reaped by its owner.
    """
    task = asyncio.create_task(coroutine)

    def _report(done: asyncio.Task[None]) -> None:
        """Log one fixed reason unless the task ended by cancellation."""
        if done.cancelled():
            return
        error = done.exception()
        if error is not None:
            LOGGER.error(
                f"operation=collector_aux_task outcome=aborted task={name} "
                f"error_class={type(error).__name__}"
            )

    task.add_done_callback(_report)
    return task


async def cancel_and_reap[Result](tasks: cabc.Iterable[asyncio.Task[Result]]) -> None:
    """Cancel pending owned tasks and await their teardown.

    For example, closing a batch stream reaps its request waiters while a
    shared subprocess remains owned by the observer service.
    """
    owned = tuple(tasks)
    for task in owned:
        # Cancelling gather already signals every child. Its first finished
        # child can wake us while a sibling is still closing a database cursor.
        # Repeating cancellation here would interrupt that cleanup.
        if not task.done() and not task.cancelling():
            task.cancel()
    if owned:
        await asyncio.gather(*owned, return_exceptions=True)


async def run_bounded_workers[Item](
    items: cabc.Sequence[Item],
    worker: cabc.Callable[[Item], cabc.Awaitable[None]],
    *,
    concurrency: int,
) -> None:
    """Process ``items`` in order with at most ``concurrency`` active workers.

    Because each worker only starts the next item after the previous one
    finishes, per-call lifetimes never expire while queued behind dozens of
    earlier tasks waiting on a shared semaphore.
    """
    if not items or concurrency <= 0:
        return
    pending = collections.deque(items)

    async def _drain() -> None:
        """Pull queued items until exhausted."""
        while pending:
            await worker(pending.popleft())

    tasks = [asyncio.create_task(_drain()) for _ in range(min(concurrency, len(items)))]
    try:
        await asyncio.gather(*tasks)
    finally:
        await cancel_and_reap(tasks)


@dc.dataclass(eq=False, slots=True)
class ReadGroup:
    """Give each observer generation its own identity and pending cache loaders."""

    pending: set[asyncio.Task[object]] = dc.field(default_factory=set)


type FlightKey[Key] = tuple[ReadGroup | None, Key]


@contextlib.asynccontextmanager
async def source_read_scope() -> cabc.AsyncIterator[ReadGroup]:
    """Drain cached reads started by one generation after its workers stop.

    Yields
    ------
    ReadGroup
        For example, a refusal drains this observer's loaders before backoff
        without closing a caller-owned adapter used again on reconnect.
    """
    group = ReadGroup()
    try:
        yield group
    finally:
        while group.pending:
            await cancel_and_reap(group.pending)


def singleflight_task[Key, Result](
    inflight: dict[FlightKey[Key], asyncio.Task[Result]],
    flight: FlightKey[Key],
    *,
    capacity: int,
    load: cabc.Callable[[Key], cabc.Coroutine[object, object, Result]],
) -> asyncio.Task[Result] | None:
    """Reuse or start one keyed task within the caller's pending-work bound.

    For example, the same session and execution watermark share one task,
    while a new key is unavailable when all permitted slots are occupied.

    Returns
    -------
    asyncio.Task[Result] or None
        The shared task, or no slot for a new key.
    """
    # API waiters share the unscoped group. A generation can never cancel
    # another owner's loader, even if both callers use the same adapter key.
    group, key = flight
    task = inflight.get(flight)
    if task is not None:
        return task
    if len(inflight) >= capacity:
        return None
    task = asyncio.create_task(load(key))
    inflight[flight] = task
    if group is not None:
        group.pending.add(task)
        task.add_done_callback(group.pending.discard)

    def forget(done: asyncio.Task[Result]) -> None:
        """Remove only the task still owning this key."""
        if inflight.get(flight) is done:
            del inflight[flight]

    task.add_done_callback(forget)
    return task


class _ReadLease:
    """Defer releasing one shared permit until the last shielded task exits."""

    def __init__(self, semaphore: asyncio.Semaphore) -> None:
        """Start with one reference owned by the request."""
        self._semaphore = semaphore
        self._references = 1

    def retain_until_done(self, task: asyncio.Task[object]) -> None:
        """Retain work that may survive its caller, such as a cached CLI read."""
        self._references += 1
        task.add_done_callback(lambda _: self.release())

    def release(self) -> None:
        """Return the permit once both the request and any loaders finish."""
        self._references -= 1
        if not self._references:
            self._semaphore.release()


_READ_LEASE = contextvars.ContextVar[_ReadLease | None]("read_lease", default=None)


@contextlib.asynccontextmanager
async def read_permit(semaphore: asyncio.Semaphore) -> cabc.AsyncIterator[None]:
    """Share one permit with shielded loaders without acquiring it twice.

    Yields
    ------
    None
        For example, cancellation can return before the CLI read exits.
    """
    await semaphore.acquire()
    lease = _ReadLease(semaphore)
    try:
        with _READ_LEASE.set(lease):
            yield
    finally:
        lease.release()


async def shield_read[T](task: asyncio.Task[T]) -> T:
    """Keep a cancelled waiter's permit attached to its unfinished read.

    Returns
    -------
    T
        For example, a normal read returns its verified value.

    Raises
    ------
    asyncio.CancelledError
        If a waiter is cancelled before the shared task finishes.
    """
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        lease = _READ_LEASE.get()
        if lease is not None and not task.done():
            lease.retain_until_done(task)
        raise
