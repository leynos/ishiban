"""Cache lifecycle for the inspector title reader."""

import asyncio
import typing as typ
from unittest import mock

import msgspec
import pytest
from test_pull_request_details import _read_titles, lookup_result, url

from ishiban.domain import PullRequest
from ishiban.github_pr import PullRequestLookupResult
from ishiban.protocol import ProtocolError
from ishiban.pull_request_details import PullRequestLookup, PullRequestTitles

if typ.TYPE_CHECKING:
    from ishiban.default_branch_cache import DefaultBranchCache


def _gated_lookup(started: asyncio.Event, release: asyncio.Event) -> PullRequestLookup:
    """Return a lookup that signals start and waits for release.

    Returns
    -------
    PullRequestLookup
        Async lookup returning one title after release.
    """

    async def lookup(
        urls: list[str],
        *,
        default_branches: DefaultBranchCache | None = None,
    ) -> PullRequestLookupResult:
        """Signal start, wait for release and return one title.

        Returns
        -------
        PullRequestLookupResult
            Successful title records for the request.
        """
        _ = default_branches
        started.set()
        await release.wait()
        return lookup_result(urls)

    return lookup


@pytest.mark.asyncio
@pytest.mark.parametrize(("ttl", "initial_title"), [(300.0, "Title"), (30.0, None)])
async def test_title_cache_uses_positive_and_negative_expiry(
    ttl: float, initial_title: str | None
) -> None:
    """Successful titles and misses expire on their distinct cache schedules."""
    current_time = [100.0]
    initial = (
        lookup_result([url(1)], title_prefix=initial_title)
        if initial_title is not None
        else PullRequestLookupResult(records={}, is_partial=True)
    )
    expected = {url(1): f"{initial_title} {url(1)}"} if initial_title else {}
    adapter = mock.AsyncMock(
        side_effect=[initial, lookup_result([url(1)], title_prefix="Refreshed")]
    )

    def clock_now() -> float:
        """Return the controlled monotonic time.

        Returns
        -------
        float
            The mutable cache-test clock value.
        """
        return current_time[0]

    service = PullRequestTitles(clock=clock_now, lookup=adapter)
    assert await _read_titles(service, [url(1)]) == expected, (
        "Return the initial title or miss."
    )
    current_time[0] += ttl - 0.1
    assert await _read_titles(service, [url(1)]) == expected, (
        "Reuse the unexpired cache entry."
    )
    adapter.assert_awaited_once()
    current_time[0] += 0.2
    assert await _read_titles(service, [url(1)]) == {url(1): f"Refreshed {url(1)}"}, (
        "An expired entry must permit a fresh title lookup."
    )
    assert adapter.await_count == 2, "Refresh once after the appropriate TTL."


@pytest.mark.asyncio
async def test_partial_lookup_caches_known_title_and_missing_fact() -> None:
    """Partial adapter results keep known titles and negative-cache only misses."""
    first_url, blank_url, missing_url = url(1), url(2), url(3)
    adapter = mock.AsyncMock(
        return_value=PullRequestLookupResult(
            records={
                first_url: PullRequest(
                    url=first_url,
                    status="merged",
                    title="Known despite partial response",
                ),
                blank_url: PullRequest(
                    url=blank_url,
                    status="closed",
                    title="   ",
                ),
            },
            is_partial=True,
        )
    )
    service = PullRequestTitles(lookup=adapter)

    assert await _read_titles(service, [first_url, blank_url, missing_url]) == {
        first_url: "Known despite partial response"
    }, "Partial results should return only known nonempty titles."
    assert await _read_titles(service, [first_url, blank_url, missing_url]) == {
        first_url: "Known despite partial response"
    }, "Partial titles and misses should be cached independently."
    adapter.assert_awaited_once_with(
        [first_url, blank_url, missing_url], default_branches=mock.ANY
    )


@pytest.mark.parametrize(
    "failure",
    [
        OSError("offline"),
        TimeoutError("timeout"),
        msgspec.DecodeError("invalid payload"),
        ProtocolError("invalid lookup"),
    ],
)
@pytest.mark.asyncio
async def test_adapter_failures_return_no_untrusted_title(
    failure: Exception,
) -> None:
    """Expected lookup failures become a short negative cache entry."""
    adapter = mock.AsyncMock(side_effect=failure)
    service = PullRequestTitles(lookup=adapter)
    assert await _read_titles(service, [url(1)]) == {}, (
        "Expected adapter failures must produce no unverified title."
    )
    adapter.assert_awaited_once_with([url(1)], default_branches=mock.ANY)


@pytest.mark.asyncio
async def test_concurrent_requests_deduplicate_missing_lookup() -> None:
    """A waiter sees the first completed lookup instead of repeating it."""
    lookup_started = asyncio.Event()
    release_lookup = asyncio.Event()
    urls = [url(1)]

    adapter = mock.AsyncMock(side_effect=_gated_lookup(lookup_started, release_lookup))
    service = PullRequestTitles(lookup=adapter)

    first = asyncio.create_task(service.refresh(urls))
    await lookup_started.wait()
    second = asyncio.create_task(service.refresh(urls))
    release_lookup.set()
    results = await asyncio.gather(first, second)

    assert [result.titles for result in results] == [
        {urls[0]: f"Title {urls[0]}"}
    ] * 2, "Concurrent readers should observe the same resolved title."
    adapter.assert_awaited_once_with(urls, default_branches=mock.ANY)


@pytest.mark.asyncio
async def test_lru_cache_is_bounded_to_256_titles() -> None:
    """The least recently used title is fetched again after the cache fills."""
    adapter = mock.AsyncMock(side_effect=lookup_result)
    service = PullRequestTitles(lookup=adapter)
    urls = [url(number) for number in range(1, 258)]

    for start in range(0, len(urls), 5):
        await service.refresh(urls[start : start + 5])

    prior_calls = adapter.await_count
    await service.refresh([urls[0]])

    assert adapter.await_count == prior_calls + 1, (
        "The least recently used title should be fetched after eviction."
    )
    assert len(service._cache) == 256, (
        "The title cache must remain capped at 256 entries."
    )


@pytest.mark.asyncio
async def test_queries_complete_while_a_refresh_lookup_is_blocked() -> None:
    """Read and stack queries do not wait for a blocked refresh lookup."""
    lookup_started = asyncio.Event()
    release_lookup = asyncio.Event()

    service = PullRequestTitles(lookup=_gated_lookup(lookup_started, release_lookup))
    refresh = asyncio.create_task(service.refresh([url(1)]))
    await lookup_started.wait()
    try:
        assert await asyncio.wait_for(service.read([url(1)]), timeout=1) == {}, (
            "The read query must not wait for a blocked refresh lookup."
        )
        assert await asyncio.wait_for(service.stack_for([url(1)]), timeout=1) == {}, (
            "The stack query must not wait for a blocked refresh lookup."
        )
    finally:
        release_lookup.set()

    result = await refresh
    assert result.titles == {url(1): f"Title {url(1)}"}, (
        "The refresh must still cache its title after the queries complete."
    )
