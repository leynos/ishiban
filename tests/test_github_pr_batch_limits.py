"""Prove that GitHub refusals stop a lookup across URL batch boundaries."""

from unittest import mock

import httpx2
import pytest
from test_github_pr_support import make_mock_app_reader

from ishiban.github_app_config import GitHubRateLimitError
from ishiban.github_app_http import GitHubPR, GitHubRepository, GitHubResult
from ishiban.github_pr import read_pull_requests


@pytest.mark.asyncio
@pytest.mark.parametrize("signal", ["refused", "partial", "ordinary"])
async def test_only_a_rate_limit_stops_later_pr_batches(signal: str) -> None:
    """A quota refusal stops the lookup without discarding usable aliases."""
    urls = [f"https://github.com/example/project/pull/{n}" for n in range(1, 82)]
    item = GitHubRepository(pull_request=GitHubPR("Kept", "OPEN", is_draft=False))
    success = (GitHubResult(data={"p0": item}), 0)
    middle = {
        "refused": GitHubRateLimitError("limited", retry_after_seconds=300),
        "partial": (GitHubResult(data={"p0": item}, partial_failure="rate_limited"), 1),
        "ordinary": TimeoutError("deadline"),
    }
    transport = mock.AsyncMock(side_effect=[success, middle[signal], success])
    result = await read_pull_requests(urls, transport=transport)
    expected = {
        "refused": [urls[0]],
        "partial": [urls[0], urls[40]],
        "ordinary": [urls[0], urls[80]],
    }
    assert list(result.records) == expected[signal], "Retain exactly the usable facts."
    assert result.is_partial, "Omitted facts must remain visible as a partial result."
    assert result.failure == ("deadline" if signal == "ordinary" else "rate_limited"), (
        "Report the cause of the partial lookup."
    )
    assert transport.await_count == (3 if signal == "ordinary" else 2), (
        "A rate limit must prevent the next transport call."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 403, 200])
async def test_a_refused_lookup_stops_at_the_first_http_request(status: int) -> None:
    """A missing owner must not hide the rate limit from the next URL batch."""
    urls = ["https://github.com/uninstalled/repo/pull/1"]
    urls.extend(f"https://github.com/example/project/pull/{n}" for n in range(1, 81))
    response = httpx2.Response(
        status,
        headers={"Retry-After": "300"},
        json={
            "data": {
                "p1": {
                    "pullRequest": {"title": "Kept", "state": "OPEN", "isDraft": False}
                }
            },
            "errors": [{"type": "RATE_LIMITED"}],
        },
    )
    handler = mock.Mock(return_value=response)
    reader = make_mock_app_reader(handler, owners=("example",))
    result = await read_pull_requests(urls, transport=reader)
    handler.assert_called_once()
    assert result.is_partial, "Missing owners and refused reads leave gaps."
    assert result.failure == "rate_limited", (
        "The refusal takes precedence over the uninstalled owner."
    )
    assert list(result.records) == ([urls[1]] if status == 200 else []), (
        "Only an accessible GraphQL alias may supply PR facts."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 403])
async def test_secondary_limit_message_stops_both_loops(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    """With quota left, a secondary limit still rules out groups and batches."""
    urls = [f"https://github.com/example/project/pull/{n}" for n in range(1, 42)]
    urls[1] = "https://github.com/leynos/other/pull/2"
    error = {"message": "You have exceeded a secondary rate limit. Private marker."}
    payload = {
        "data": {
            "p0": {"pullRequest": {"title": "Kept", "state": "OPEN", "isDraft": False}}
        },
        "errors": [error],
    }
    handler = mock.Mock(
        return_value=httpx2.Response(
            status,
            headers={"X-RateLimit-Remaining": "7"},
            json=error if status == 403 else payload,
        )
    )
    result = await read_pull_requests(urls, transport=make_mock_app_reader(handler))
    handler.assert_called_once()
    assert result.failure == "rate_limited", "Stop even with primary quota remaining."
    assert list(result.records) == ([urls[0]] if status == 200 else []), (
        "Keep accessible data from the partially refused GraphQL response."
    )
    assert "Private marker" not in caplog.text, "Response messages stay private."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [
        b'{"message":"Resource not accessible by integration"}',
        b'{"message":"Resource denied","data":"secondary rate limit"}',
        b"not JSON",
        b"x" * 270_000,
    ],
    ids=["permission", "unrelated", "malformed", "oversized"],
)
async def test_other_forbidden_bodies_remain_auth_failures(content: bytes) -> None:
    """A 403 without a recognized quota signal still allows the next batch."""
    urls = [f"https://github.com/example/project/pull/{n}" for n in range(1, 42)]
    handler = mock.Mock(
        side_effect=[
            httpx2.Response(403, content=content),
            httpx2.Response(403, content=content),
        ]
    )
    result = await read_pull_requests(urls, transport=make_mock_app_reader(handler))
    assert result.failure == "auth", "Retain the redacted authorization category."
    assert handler.call_count == 2, "An ordinary refusal does not stop the lookup."


@pytest.mark.asyncio
async def test_partial_defaults_survive_and_the_next_lookup_can_read() -> None:
    """A rate limit ends one lookup and leaves its observed default usable."""
    urls = [f"https://github.com/example/project/pull/{n}" for n in range(1, 42)]
    repo = {
        "defaultBranchRef": {"name": "trunk"},
        "pullRequest": {"title": "Kept", "state": "OPEN", "isDraft": False},
    }
    handler = mock.Mock(
        side_effect=[
            httpx2.Response(
                200, json={"data": {"p0": repo}, "errors": [{"type": "RATE_LIMITED"}]}
            ),
            httpx2.Response(200, json={"data": {"p0": repo}}),
        ]
    )
    reader = make_mock_app_reader(handler)
    first = await read_pull_requests(urls, transport=reader)
    handler.assert_called_once()
    assert first.default_branches == {"example/project": "trunk"}, (
        "Keep the repository default from the partially refused response."
    )
    assert first.records[urls[0]].default_branch_name == "trunk", (
        "Keep the same default on the accessible PR."
    )

    later = await read_pull_requests([urls[-1]], transport=reader)
    assert list(later.records) == [urls[-1]], "A new lookup can fetch the skipped PR."
    assert not later.is_partial, "The earlier rate limit must not leak into this call."
    assert handler.call_count == 2, "Only the new lookup starts a second request."
