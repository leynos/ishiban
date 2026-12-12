"""Bounded, identity-free diagnostics for GitHub App GraphQL batches."""

import logging
import time
import typing as typ

import msgspec

from ishiban.github_app_config import GitHubAppError
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    from ishiban.github_app_http import GitHubResult

LOGGER = logging.getLogger("ishiban.github_app_transport")
MAX_ELAPSED_MS = 60_000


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


def log_batch_timing(started_at: float, outcome: str) -> None:
    """Emit one fixed-label timing, capping only the measured integer."""
    elapsed_ms = min(
        MAX_ELAPSED_MS, max(0, int((time.monotonic() - started_at) * 1000))
    )
    level = {
        "ok": logging.DEBUG,
        "cancelled": logging.INFO,
    }.get(outcome, logging.WARNING)
    LOGGER.log(
        level,
        "operation=github_transport command_class=graphql deadline_class=45s "
        "outcome=%s elapsed_ms=%d",
        outcome,
        elapsed_ms,
    )
