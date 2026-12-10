"""Shared GitHub lookup doubles for bounded adapter tests."""

import asyncio
import typing as typ

from ishiban.github_pr import _PullRequestLookup

if typ.TYPE_CHECKING:
    from ishiban.pull_request_details import PullRequestLookup


def partial_lookup(failure: str | None = "cli") -> PullRequestLookup:
    """Return a lookup reporting an empty partial result.

    Returns
    -------
    PullRequestLookup
        Async lookup returning no records, a partial marker and ``failure``.
    """

    async def lookup(urls: list[str], **options: object) -> _PullRequestLookup:
        """Return an empty partial lookup.

        Returns
        -------
        _PullRequestLookup
            No records, a partial marker and the configured failure.
        """
        _ = urls, options
        await asyncio.sleep(0)
        return _PullRequestLookup(records={}, is_partial=True, failure=failure)

    return lookup


def raising_lookup(error: BaseException) -> PullRequestLookup:
    """Return a lookup that raises ``error`` when called.

    Returns
    -------
    PullRequestLookup
        Async lookup that raises the supplied failure.
    """

    async def lookup(urls: list[str], **options: object) -> _PullRequestLookup:
        """Raise the supplied lookup failure."""
        _ = urls, options
        await asyncio.sleep(0)
        raise error

    return lookup
