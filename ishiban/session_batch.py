"""Own bounded concurrent member tasks without depending on a transport."""

import asyncio
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def start_results[Result](
    candidates: cabc.Iterable[str],
    resolve_one: cabc.Callable[[str], cabc.Coroutine[object, object, Result]],
) -> list[asyncio.Task[Result]]:
    """Start one owned waiter for each candidate identity.

    For example, a cached activity frame can be delivered while cold reads run.

    Returns
    -------
    list[asyncio.Task[Result]]
        Tasks owned by the caller until they complete or are reaped.
    """
    return [asyncio.create_task(resolve_one(session_id)) for session_id in candidates]


async def completed_results[Result](
    tasks: list[asyncio.Task[Result]],
) -> cabc.AsyncGenerator[Result]:
    """Yield each member when it completes, preserving per-item progress.

    For example, one slow provider does not hold a successful sibling result.

    Yields
    ------
    Result
        Each independently completed member.
    """
    for completed in asyncio.as_completed(tasks):
        yield await completed
