"""Classify GitHub App batch outcomes and log their bounded timing.

``GitHubAppTransport`` awaits each batch through ``measured_batch``, which
records one identity-free timing. ``failure_category`` is shared more widely:
``ishiban.github_app_batch`` and ``ishiban.github_pr`` use it so every GitHub
failure maps to the same fixed category. For example, a ``TimeoutError`` is
always ``"deadline"``.

Records use the logger name ``ishiban.github_app_transport``, not this module's
name; filter on that name. The logger stays on the standard library because
``ishiban serve`` shares it and installs no Femtologging handler. See ADR 0014.
"""

import asyncio
import contextlib
import logging
import typing as typ

import msgspec

from ishiban.github_app_config import GitHubAppError
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_http import GitHubResult

LOGGER = logging.getLogger("ishiban.github_app_transport")
MAX_ELAPSED_MS = 60_000
MAX_LOGGED_COUNT = 999_999
_QUIET_LEVELS = {"ok": logging.DEBUG, "cancelled": logging.INFO}


def batch_outcome(urls: list[str], result: tuple[GitHubResult, int]) -> str:
    """Classify only complete PR aliases as a successful batch.

    Returns
    -------
    str
        ``ok`` or ``partial`` without recording any requested identity.
    """
    response, code = result
    if code or response.errors:
        return "partial"
    if response.data is None:
        return "partial"
    for index in range(len(urls)):
        repository = response.data.get(f"p{index}")
        if repository is None or repository.pull_request is None:
            return "partial"
    return "ok"


def failure_category(
    error: BaseException, *, fallback: typ.Literal["cli", "error"] = "cli"
) -> str:
    """Map a GitHub failure to one fixed category without exception text.

    Returns
    -------
    str
        One ADR 0011 GitHub diagnostic category. The caller selects the
        fixed fallback for an otherwise unexpected error.
    """
    match error:
        case TimeoutError():
            return "deadline"
        case ProtocolError() | msgspec.DecodeError():
            return "protocol"
        case GitHubAppError():
            return error.category
        case _:
            return fallback


def log_batch_timing(elapsed_seconds: float, outcome: str) -> None:
    """Emit one fixed-label timing, capping only the measured integer."""
    elapsed_ms = min(MAX_ELAPSED_MS, max(0, int(elapsed_seconds * 1000)))
    LOGGER.log(
        _QUIET_LEVELS.get(outcome, logging.WARNING),
        "operation=github_transport command_class=graphql deadline_class=45s "
        "outcome=%s elapsed_ms=%d",
        outcome,
        elapsed_ms,
    )


def log_rate_limit(*, retry_after_seconds: int | None, remaining: int | None) -> None:
    """Record the wait and quota GitHub gave when it refused a request.

    For example, a header that GitHub omitted is logged as ``unknown``.
    """
    LOGGER.warning(
        "operation=github_transport event=rate_limited "
        "retry_after_seconds=%s remaining=%s",
        _bounded_count(retry_after_seconds),
        _bounded_count(remaining),
    )


def _bounded_count(value: int | None) -> str:
    """Cap one non-negative header value.

    Returns
    -------
    str
        For example, ``"60"``, or ``"unknown"`` when GitHub sent no value.
    """
    return "unknown" if value is None else str(min(MAX_LOGGED_COUNT, value))


@contextlib.contextmanager
def measured_token_retry() -> cabc.Iterator[None]:
    """Record how the one attempt after a rejected token ended.

    Yields
    ------
    None
        Control while the caller refreshes the token and sends again.

    Raises
    ------
    asyncio.CancelledError
        If the caller is cancelled during the second attempt.
    """
    outcome = "error"
    try:
        yield
        outcome = "ok"
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except BaseException as error:
        outcome = failure_category(error, fallback="error")
        raise
    finally:
        LOGGER.log(
            _QUIET_LEVELS.get(outcome, logging.WARNING),
            "operation=github_transport event=token_retry attempt=2 outcome=%s",
            outcome,
        )


async def measured_batch(
    urls: list[str],
    read: cabc.Awaitable[tuple[GitHubResult, int]],
    *,
    monotonic: cabc.Callable[[], float],
) -> tuple[GitHubResult, int]:
    """Await one batch read and record its outcome and elapsed time once.

    ``monotonic`` supplies seconds from the same clock that bounds ``read``.

    Returns
    -------
    tuple[GitHubResult, int]
        The unchanged result of ``read``.

    Raises
    ------
    asyncio.CancelledError
        If cancelled by the caller.
    """
    started_at, outcome = monotonic(), "error"
    try:
        result = await read
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except BaseException as error:
        outcome = failure_category(error, fallback="error")
        raise
    else:
        outcome = batch_outcome(urls, result)
        return result
    finally:
        log_batch_timing(monotonic() - started_at, outcome)
