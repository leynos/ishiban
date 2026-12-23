"""Prove that one lookup object owns, bounds and closes the GitHub App client."""

import asyncio
import typing as typ
from unittest import mock

import pytest
from test_github_pr_support import make_alias_graphql_handler, make_mock_app_client

from ishiban import pull_request_details
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.github_app_config import GitHubAppAuthError
from ishiban.github_app_lookup import LOOKUP_BUDGET_SECONDS, AppPullRequestLookup
from ishiban.pull_request_details import LOOKUP_TIMEOUT_SECONDS, PullRequestTitles

if typ.TYPE_CHECKING:
    from ishiban.github_app_http import GitHubResult
    from ishiban.github_app_transport import GitHubAppTransport

URLS = [f"https://github.com/leynos/ishiban/pull/{number}" for number in range(1, 43)]


def _client() -> tuple[GitHubAppTransport, mock.Mock]:
    """Wrap one in-process App client so a test can inspect its calls.

    Returns
    -------
    tuple[GitHubAppTransport, mock.Mock]
        The client and the spy that stands in for it.
    """
    client = make_mock_app_client(("leynos",), make_alias_graphql_handler([]))
    return client, mock.Mock(
        read_pr_batch=mock.AsyncMock(wraps=client.read_pr_batch),
        close=mock.AsyncMock(wraps=client.close),
    )


@pytest.mark.asyncio
async def test_title_lookups_share_one_client_until_it_is_closed() -> None:
    """The client is built for the first lookup, reused, and closed once."""
    _, spy = _client()
    build = mock.Mock(return_value=spy)
    lookup = AppPullRequestLookup(build)
    reader = PullRequestTitles(lookup=lookup)
    build.assert_not_called()
    for url in URLS[:2]:
        assert await reader.read([url]) == {}, "A query must not start a lookup."
        await reader.refresh([url])
        assert await reader.read([url]) == {url: "leynos/ishiban"}, (
            "Each lookup must read its title through the App client."
        )
    build.assert_called_once_with()
    assert [call.args[0] for call in spy.read_pr_batch.await_args_list] == [
        [url] for url in URLS[:2]
    ], "Each refresh must read its own URL through the shared client."
    assert [
        call.kwargs["known_defaults"] for call in spy.read_pr_batch.await_args_list
    ] == [{}, {"leynos/ishiban": "main"}], (
        "A default branch learned once must not be requested again."
    )
    spy.close.assert_not_awaited()
    await lookup.close()
    await lookup.close()
    spy.close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_batches_share_one_budget_below_the_reader_limit() -> None:
    """A second batch gets only the time that the first one left."""
    client, spy = _client()
    now = 100.0

    async def read_slowly(
        urls: list[str], *, known_defaults: dict[str, str], budget_seconds: float
    ) -> tuple[GitHubResult, int]:
        """Spend four seconds on each batch.

        Returns
        -------
        tuple[GitHubResult, int]
            The client's ordinary reply.
        """
        nonlocal now
        now += 4
        return await client.read_pr_batch(
            urls, known_defaults=known_defaults, budget_seconds=budget_seconds
        )

    spy.read_pr_batch = mock.AsyncMock(side_effect=read_slowly)
    cache = DefaultBranchCache(clock=lambda: now)
    lookup = AppPullRequestLookup(lambda: spy, clock=lambda: now)
    result = await lookup(URLS, default_branches=cache)
    await lookup.close()
    assert set(result.records) == set(URLS), "Both batches must be returned."
    assert [
        call.kwargs["budget_seconds"] for call in spy.read_pr_batch.await_args_list
    ] == [LOOKUP_BUDGET_SECONDS, LOOKUP_BUDGET_SECONDS - 4], (
        "The budget covers the whole lookup, not each batch."
    )
    assert LOOKUP_BUDGET_SECONDS < LOOKUP_TIMEOUT_SECONDS, (
        "The client must stop first, or finished installations are lost."
    )


@pytest.mark.asyncio
async def test_a_failed_build_is_reported_and_tried_again() -> None:
    """Settings that are fixed while the board runs work at the next lookup."""
    _, spy = _client()
    build = mock.Mock(side_effect=[GitHubAppAuthError("not configured"), spy])
    lookup = AppPullRequestLookup(build)
    now = 0.0
    reader = PullRequestTitles(clock=lambda: now, lookup=lookup)
    first = await reader.refresh(URLS[:1])
    assert (first.titles, first.failure) == ({}, "auth"), "Report missing settings."
    now = 60.0
    second = await reader.refresh(URLS[:1])
    assert second.titles == {URLS[0]: "leynos/ishiban"}, "Use the corrected settings."
    await lookup.close()
    spy.close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_a_lookup_without_a_factory_reports_auth() -> None:
    """A board composed without GitHub access says so and opens no client."""
    lookup = AppPullRequestLookup()
    refresh = await PullRequestTitles(lookup=lookup).refresh(URLS[:1])
    assert (refresh.titles, refresh.failure) == ({}, "auth"), "Never guess a client."
    await lookup.close()


@pytest.mark.asyncio
async def test_reader_stops_a_lookup_that_ignores_its_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reader's own limit also bounds a lookup supplied by a caller."""
    monkeypatch.setattr(pull_request_details, "LOOKUP_TIMEOUT_SECONDS", 0.01)
    lookup = mock.Mock(side_effect=lambda *_args, **_options: asyncio.Event().wait())
    async with asyncio.timeout(5):
        refresh = await PullRequestTitles(lookup=lookup).refresh(URLS[:1])
    assert (refresh.titles, refresh.failure) == ({}, "deadline"), "Report the limit."
