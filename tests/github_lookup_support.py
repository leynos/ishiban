"""Shared GitHub lookup doubles for bounded adapter tests."""

import asyncio
import typing as typ

from ishiban.github_pr import PullRequestLookupResult

if typ.TYPE_CHECKING:
    from ishiban.pull_request_details import PullRequestLookup


def partial_lookup(failure: str | None = "cli") -> PullRequestLookup:
    """Return a lookup reporting an empty partial result.

    Returns
    -------
    PullRequestLookup
        Async lookup returning no records, a partial marker and ``failure``.
    """

    async def lookup(urls: list[str], **options: object) -> PullRequestLookupResult:
        """Return an empty partial lookup.

        Returns
        -------
        PullRequestLookupResult
            No records, a partial marker and the configured failure.
        """
        _ = urls, options
        await asyncio.sleep(0)
        return PullRequestLookupResult(records={}, is_partial=True, failure=failure)

    return lookup


def raising_lookup(error: BaseException) -> PullRequestLookup:
    """Return a lookup that raises ``error`` when called.

    Returns
    -------
    PullRequestLookup
        Async lookup that raises the supplied failure.
    """

    async def lookup(urls: list[str], **options: object) -> PullRequestLookupResult:
        """Raise the supplied lookup failure."""
        _ = urls, options
        await asyncio.sleep(0)
        raise error

    return lookup
