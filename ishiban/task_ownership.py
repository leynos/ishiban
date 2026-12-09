"""Reap asyncio tasks owned by a response stream or metadata service."""

import asyncio
import collections
import contextlib
import fcntl
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib


@contextlib.contextmanager
def collector_lock(directory: pathlib.Path) -> cabc.Iterator[None]:
    """Exclude a second collector; for example, lock the shared state directory.

    Yields
    ------
    None
        Exclusive ownership of the collector state directory.
    """
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / "collector.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


async def cancel_and_reap[Result](tasks: cabc.Iterable[asyncio.Task[Result]]) -> None:
    """Cancel pending owned tasks and await their teardown.

    For example, closing a batch stream reaps its request waiters while a
    shared subprocess remains owned by the observer service.
    """
    owned = tuple(tasks)
    for task in owned:
        if not task.done():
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


def singleflight_task[Key, Result](
    inflight: dict[Key, asyncio.Task[Result]],
    key: Key,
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
    task = inflight.get(key)
    if task is not None:
        return task
    if len(inflight) >= capacity:
        return None
    task = asyncio.create_task(load(key))
    inflight[key] = task

    def forget(done: asyncio.Task[Result]) -> None:
        """Remove only the task still owning this key."""
        if inflight.get(key) is done:
            del inflight[key]

    task.add_done_callback(forget)
    return task
