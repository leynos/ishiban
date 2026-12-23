"""Exercise bounded, cached title lookups for inspector-selected PRs."""

from unittest import mock

import msgspec
import pytest
from diagnostic_assertions import assert_warning_contract

import ishiban.pull_request_details as details
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.domain import PullRequest
from ishiban.github_pr import PullRequestLookupResult
from ishiban.github_translation import GitHubStackFacts
from ishiban.protocol import ProtocolError
from ishiban.pull_request_details import PullRequestTitles

URL_ROOT = "https://github.com/example/project/pull/"


def url(number: int) -> str:
    """Return one valid GitHub PR URL for a requested positive number.

    Returns
    -------
    str
        A URL accepted by the existing GitHub adapter.
    """
    return f"{URL_ROOT}{number}"


def lookup_result(
    urls: list[str],
    *,
    status: str = "open",
    title_prefix: str = "Title",
    **_: object,
) -> PullRequestLookupResult:
    """Build the existing adapter result shape for these bounded URLs.

    Returns
    -------
    PullRequestLookupResult
        One known title per requested URL.
    """
    return PullRequestLookupResult(
        records={
            request_url: PullRequest(
                url=request_url,
                status=status,
                title=f"{title_prefix} {request_url}",
            )
            for request_url in urls
        },
        is_partial=False,
    )


async def _read_titles(service: PullRequestTitles, urls: list[str]) -> dict[str, str]:
    """Run the explicit refresh command, then the read-only title query.

    Returns
    -------
    dict of str to str
        Cached titles for the supplied URLs.
    """
    await service.refresh(urls)
    return await service.read(urls)


@pytest.mark.asyncio
async def test_composed_reader_keeps_one_app_transport_between_lookups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reader composed without a directory must not reconnect each time."""
    transport = mock.AsyncMock()
    build = mock.Mock(return_value=transport)
    monkeypatch.setattr(details, "build_github_app_transport", build)
    adapter = mock.AsyncMock(side_effect=[lookup_result([url(n)]) for n in (1, 2)])
    monkeypatch.setattr(details, "read_pull_requests", adapter)

    reader = details.app_pull_request_titles(None)
    for number in (1, 2):
        requested = [url(number)]
        assert await _read_titles(reader, requested) == {
            requested[0]: f"Title {requested[0]}"
        }, "The ordinary service must use the shared App adapter."
    build.assert_called_once_with(None)
    transport.close.assert_not_awaited()
    await reader.close()
    transport.close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_injected_default_branch_cache_receives_discovered_defaults() -> None:
    """The inspector applies lookup-observed defaults to its injected cache."""
    requested = [url(1)]
    cache = DefaultBranchCache(clock=lambda: 10.0)
    lookup = PullRequestLookupResult(
        records={requested[0]: PullRequest(requested[0], "open", "Title")},
        is_partial=False,
        default_branches={"example/project": "main"},
    )
    adapter = mock.AsyncMock(return_value=lookup)
    reader = PullRequestTitles(lookup=adapter, default_branches=cache)

    await _read_titles(reader, requested)

    assert cache.get("example/project") == "main", (
        "The inspector must write observed defaults through its injected cache."
    )
    adapter.assert_awaited_once_with(requested, default_branches=cache)


@pytest.mark.asyncio
async def test_stack_facts_share_the_bounded_title_lookup_and_cache() -> None:
    """One inspector read supplies titles and branch facts without another CLI call."""
    requested = [url(740), url(364)]
    facts = GitHubStackFacts(
        base_ref_name="prerequisite",
        head_ref_name="dependent",
        is_cross_repository=False,
        merged_at=None,
    )
    lookup = PullRequestLookupResult(
        records={requested[1]: PullRequest(requested[1], "open", "Dependent")},
        is_partial=True,
        stack={requested[1]: facts},
    )
    adapter = mock.AsyncMock(return_value=lookup)
    reader = PullRequestTitles(lookup=adapter)

    expected_titles = {requested[1]: "Dependent"}
    expected_stack = {
        requested[1]: {
            "baseRefName": "prerequisite",
            "headRefName": "dependent",
            "isCrossRepository": False,
            "mergedAt": None,
        }
    }
    assert await _read_titles(reader, requested) == expected_titles, (
        "The first read must retain a successful sibling's title."
    )
    assert await reader.stack_for(requested) == expected_stack, (
        "Partial lookup must retain the successful sibling's typed stack facts."
    )
    assert await _read_titles(reader, requested) == expected_titles, (
        "The second read must serve the title from cache."
    )
    adapter.assert_awaited_once_with(requested, default_branches=mock.ANY)


@pytest.mark.parametrize(
    ("outcome", "category"),
    [
        ("complete", None),
        ("empty", None),
        ("partial", "partial"),
        ("failed", "cli"),
        ("deadline", "deadline"),
        ("protocol", "protocol"),
        ("decode", "protocol"),
    ],
)
@pytest.mark.asyncio
async def test_lookup_diagnostics_preserve_partial_titles_and_cache_outcomes(
    caplog: pytest.LogCaptureFixture,
    outcome: str,
    category: str | None,
) -> None:
    """A partial lookup remains visible diagnostically without losing its titles."""
    requested = [url(1), url(2)]
    retained = requested if outcome == "complete" else requested[:1]
    records = (
        lookup_result(retained).records if outcome in {"complete", "partial"} else {}
    )
    failures = {
        "failed": OSError("DO_NOT_LOG_PROVIDER_PAYLOAD"),
        "deadline": TimeoutError("DO_NOT_LOG_PROVIDER_PAYLOAD"),
        "protocol": ProtocolError("DO_NOT_LOG_PROVIDER_PAYLOAD"),
        "decode": msgspec.DecodeError("DO_NOT_LOG_PROVIDER_PAYLOAD"),
    }
    read = mock.AsyncMock(
        return_value=PullRequestLookupResult(
            records=records, is_partial=outcome == "partial"
        ),
        side_effect=failures.get(outcome),
    )
    reader = PullRequestTitles(lookup=read)

    first = await _read_titles(reader, requested)

    expected = {request_url: record.title for request_url, record in records.items()}
    assert first == await _read_titles(reader, requested) == expected, (
        "Complete, partial and empty results must retain exactly their known "
        "sibling titles."
    )
    assert read.await_count == 1, (
        "Positive and negative cache hits must avoid another lookup."
    )
    outcome = "incomplete" if category == "partial" else "unavailable"
    expected = (
        []
        if category is None
        else [(details.__name__, f"PR titles {outcome} category={category}")]
    )
    assert_warning_contract(
        caplog,
        expected,
        secrets=("DO_NOT_LOG_PROVIDER_PAYLOAD", *requested),
    )


@pytest.mark.asyncio
async def test_reads_titles_for_terminal_and_active_pull_requests() -> None:
    """Title enrichment does not filter by PR lifecycle status."""
    urls = [url(1), url(2), url(3)]
    records = {
        urls[0]: PullRequest(url=urls[0], status="closed", title="Closed PR"),
        urls[1]: PullRequest(url=urls[1], status="merged", title="Merged PR"),
        urls[2]: PullRequest(url=urls[2], status="draft", title="Draft PR"),
    }
    adapter = mock.AsyncMock(
        return_value=PullRequestLookupResult(records=records, is_partial=False)
    )
    service = PullRequestTitles(lookup=adapter)
    titles = await _read_titles(service, urls)

    assert titles.get(urls[0]) == "Closed PR", "Closed PR titles must remain available."
    assert titles.get(urls[1]) == "Merged PR", "Merged PR titles must remain available."
    assert titles.get(urls[2]) == "Draft PR", "Active PR titles must remain available."
    assert set(titles) == set(urls), "Only the requested PR titles should be returned."
    adapter.assert_awaited_once_with(urls, default_branches=mock.ANY)


@pytest.mark.asyncio
async def test_ignores_invalid_urls_and_requests_only_first_five_valid() -> None:
    """Untrusted URLs never reach the adapter and each call remains bounded."""
    candidates = [
        "https://evil.invalid/repo/pull/1",
        *[url(number) for number in range(1, 8)],
    ]
    requested = candidates[1:6]
    adapter = mock.AsyncMock(return_value=lookup_result(requested))
    service = PullRequestTitles(lookup=adapter)

    titles = await _read_titles(service, candidates)

    adapter.assert_awaited_once_with(requested, default_branches=mock.ANY)
    assert set(titles) == set(requested), (
        "Only the first five valid URLs should resolve."
    )
    assert await _read_titles(service, ["https://evil.invalid/pull/9"]) == {}, (
        "An invalid URL must not produce a title."
    )
    adapter.assert_awaited_once()
