"""Bounded ``gh`` GraphQL transport and response decoding for PR metadata.

For example, ``read_github_result(urls, known_defaults=defaults)`` sends one
bounded query and decodes its JSON without interpreting pull-request facts.
"""

import asyncio
import logging
import time
import typing as typ

import msgspec

from ishiban.github_query import batch_fields
from ishiban.lody_process_cleanup import child
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MAX_GITHUB_BYTES = 2_097_152
LOGGER = logging.getLogger(__name__)
MAX_TIMING_MS = 60_000


class GitHubPR(msgspec.Struct, rename="camel"):
    """Bounded classification and inspector fields read from a GitHub PR."""

    title: str
    state: str
    is_draft: bool
    base_ref_name: str | None = None
    head_ref_name: str | None = None
    is_cross_repository: bool | None = None
    merged_at: str | None = None


class GitHubDefaultBranchRef(msgspec.Struct, rename="camel"):
    """Default branch ref read alongside one GitHub repository selection."""

    name: str | None = None


class GitHubRepository(msgspec.Struct, rename="camel"):
    """Bounded repository and PR fields returned for one GraphQL alias."""

    default_branch_ref: GitHubDefaultBranchRef | None = None
    pull_request: GitHubPR | None = None


class GitHubError(msgspec.Struct):
    """Retain an error marker while ignoring its potentially private fields."""


class GitHubResult(msgspec.Struct):
    """GraphQL data with optional failures; errors are never logged verbatim."""

    data: dict[str, GitHubRepository | None] | None = None
    errors: list[GitHubError] | None = None


def _missing_requested_pr(result: GitHubResult, requested_count: int) -> bool:
    """Detect an absent requested alias or PR without retaining its identity.

    Returns
    -------
    bool
        Whether a requested PR record is missing from this GraphQL batch.
    """
    repositories = result.data
    if repositories is None:
        return True
    return any(
        (repository := repositories.get(f"p{index}")) is None
        or repository.pull_request is None
        for index in range(requested_count)
    )


async def read_github_result(
    urls: list[str],
    *,
    known_defaults: cabc.Mapping[str, str] | None = None,
) -> tuple[GitHubResult, int]:
    """Time one bounded GraphQL batch using only fixed diagnostic categories.

    Returns
    -------
    tuple[GitHubResult, int]
        Decoded GraphQL data and the CLI exit status.

    Raises
    ------
    OSError
        If the CLI cannot start or its transport fails.
    TimeoutError
        If the bounded transport deadline expires.
    asyncio.CancelledError
        If the caller cancels the lookup.
    ProtocolError
        If the CLI pipes are unavailable or the response is too large.
    msgspec.DecodeError
        If the CLI response is not valid GraphQL JSON.
    """
    started_at = time.monotonic()
    outcome = "error"
    try:
        result, returncode = await _read_github_result(
            urls, known_defaults=known_defaults
        )
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except TimeoutError:
        outcome = "deadline"
        raise
    except ProtocolError, msgspec.DecodeError:
        outcome = "protocol"
        raise
    except OSError:
        outcome = "cli"
        raise
    else:
        outcome = (
            "partial"
            if returncode != 0
            or result.errors
            or _missing_requested_pr(result, len(urls))
            else "ok"
        )
        return result, returncode
    finally:
        elapsed_ms = min(MAX_TIMING_MS, int((time.monotonic() - started_at) * 1000))
        level = {"ok": logging.DEBUG, "cancelled": logging.INFO}.get(
            outcome, logging.WARNING
        )
        LOGGER.log(
            level,
            "operation=github_transport command_class=graphql deadline_class=45s "
            "outcome=%s elapsed_ms=%d",
            outcome,
            elapsed_ms,
        )


async def _read_github_result(
    urls: list[str],
    *,
    known_defaults: cabc.Mapping[str, str] | None = None,
) -> tuple[GitHubResult, int]:
    """Query one bounded batch and decode its JSON result.

    Returns
    -------
    tuple[GitHubResult, int]
        Decoded GraphQL data and the CLI exit status.

    Raises
    ------
    ProtocolError
        If required pipes are unavailable or the response exceeds its bound.
    """
    fields = batch_fields(urls, known_defaults=known_defaults)
    request = msgspec.json.encode({"query": "query {" + " ".join(fields) + "}"})
    async with (
        asyncio.timeout(45),
        child(("gh", "api", "graphql", "--input", "-")) as process,
    ):
        if process.stdin is None or process.stdout is None:
            message = "GitHub CLI pipes are unavailable."
            raise ProtocolError(message)
        process.stdin.write(request)
        await process.stdin.drain()
        process.stdin.close()
        chunks = bytearray()
        while block := await process.stdout.read(65_536):
            chunks.extend(block)
            if len(chunks) > MAX_GITHUB_BYTES:
                message = "GitHub response exceeds its bound."
                raise ProtocolError(message)
        output = bytes(chunks)
        returncode = await process.wait()
    return msgspec.json.decode(output, type=GitHubResult), returncode
