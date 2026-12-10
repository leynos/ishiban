"""Read-only queries and explicit commands for the inspector reader."""

import asyncio
from unittest import mock

import pytest
from test_inspector_default_cache import PR_URL

from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.domain import PullRequest
from ishiban.github_pr import _PullRequestLookup
from ishiban.pull_request_details import PullRequestTitles


async def _forbidden_lookup(
    urls: list[str], *, default_branches: DefaultBranchCache | None = None
) -> _PullRequestLookup:
    """Fail if a read-only query performs an upstream lookup.

    Raises
    ------
    AssertionError
        If the query path calls this lookup.
    """
    _ = urls, default_branches
    await asyncio.sleep(0)
    raise AssertionError


@pytest.mark.asyncio
async def test_inspector_query_path_performs_no_io_or_memo_write() -> None:
    """The title and stack queries stay read-only for uncached URLs."""
    cache = mock.Mock(spec=DefaultBranchCache)
    reader = PullRequestTitles(lookup=_forbidden_lookup, default_branches=cache)

    assert await reader.read([PR_URL]) == {}, (
        "An uncached title query must not perform the forbidden lookup."
    )
    assert await reader.stack_for([PR_URL]) == {}, (
        "An uncached stack query must not perform the forbidden lookup."
    )
    assert not cache.mock_calls, (
        "The query path must not write or seed the default-branch memo."
    )


async def _title_lookup(
    urls: list[str], *, default_branches: DefaultBranchCache | None = None
) -> _PullRequestLookup:
    """Return one complete title record.

    Returns
    -------
    _PullRequestLookup
        One title record and no discovered default.
    """
    _ = urls, default_branches
    await asyncio.sleep(0)
    return _PullRequestLookup(
        records={PR_URL: PullRequest(url=PR_URL, status="open", title="Work")},
        is_partial=False,
    )


@pytest.mark.asyncio
async def test_inspector_refresh_is_the_explicit_memo_command() -> None:
    """The refresh command caches titles and returns typed facts."""
    reader = PullRequestTitles(lookup=_title_lookup)

    refresh = await reader.refresh([PR_URL])

    assert refresh.titles == {PR_URL: "Work"}, (
        "The command must return the typed titles it cached."
    )
    assert refresh.is_partial is False, "A complete lookup is not partial."
    assert refresh.failure is None, "A successful lookup has no failure category."
    assert await reader.read([PR_URL]) == {PR_URL: "Work"}, (
        "The read-only query must serve the refreshed title."
    )
