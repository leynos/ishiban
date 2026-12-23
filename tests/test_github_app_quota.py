"""Exhausted GitHub quota stays distinct from refusals and from partial data."""

import typing as typ

import httpx2
import pytest
from test_github_pr_support import make_mock_app_client, make_mock_app_reader
from test_pull_requests import PR_URL

from ishiban.github_app_config import GitHubAppAuthError, GitHubRateLimitError
from ishiban.github_pr import read_pull_requests

if typ.TYPE_CHECKING:
    from ishiban.github_pr import GitHubTransport

_OTHER_URL = "https://github.com/example/project/pull/2"
_ONE_PR: dict[str, object] = {
    "p0": {"pullRequest": {"title": "Kept", "state": "OPEN", "isDraft": False}},
    "p1": None,
}


def _graphql_errors(data: object, *, remaining: int | None) -> GitHubTransport:
    """Build a reader for an HTTP 200 GraphQL body that carries errors.

    Returns
    -------
    GitHubTransport
        Reader whose response reports ``remaining`` quota, if supplied.
    """
    headers = {} if remaining is None else {"X-RateLimit-Remaining": str(remaining)}
    return make_mock_app_reader(
        lambda _request: httpx2.Response(
            200, headers=headers, json={"data": data, "errors": [{}]}
        ),
        owners=("example",),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("remaining", "failure"),
    [(0, "rate_limited"), (1, None), (None, None)],
    ids=["exhausted", "one-left", "no-header"],
)
async def test_graphql_errors_keep_data_and_name_only_exhausted_quota(
    remaining: int | None, failure: str | None
) -> None:
    """Errors at zero quota are ``rate_limited``; others are merely partial."""
    reader = _graphql_errors(_ONE_PR, remaining=remaining)
    result, code = await reader([PR_URL, _OTHER_URL])
    assert result.partial_failure == failure, "Only zero quota is a rate limit."
    assert code == int(failure is not None), "A quota failure marks the batch partial."
    lookup = await read_pull_requests([PR_URL, _OTHER_URL], transport=reader)
    assert {url: pr.title for url, pr in lookup.records.items()} == {PR_URL: "Kept"}, (
        "The accessible PR must survive its sibling's error."
    )
    assert lookup.is_partial, "GraphQL errors always leave the lookup partial."
    assert lookup.failure == failure, "The lookup must report the same category."


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [None, {}], ids=["null", "empty"])
async def test_exhausted_quota_without_data_is_a_rate_limit_failure(
    data: object,
) -> None:
    """With nothing to keep, exhaustion fails the batch instead of emptying it."""
    reader = _graphql_errors(data, remaining=0)
    with pytest.raises(GitHubRateLimitError):
        await reader([PR_URL])
    lookup = await read_pull_requests([PR_URL], transport=reader)
    assert lookup.records == {}, "No PR facts may be invented."
    assert lookup.failure == "rate_limited", "The cause must reach the caller."


@pytest.mark.asyncio
@pytest.mark.parametrize("is_graphql", [True, False], ids=["graphql", "rest"])
@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"X-RateLimit-Remaining": "0"}, GitHubRateLimitError),
        ({"Retry-After": "30"}, GitHubRateLimitError),
        ({"X-RateLimit-Remaining": "1"}, GitHubAppAuthError),
        ({}, GitHubAppAuthError),
    ],
    ids=["exhausted", "secondary-limit", "quota-left", "no-hints"],
)
async def test_forbidden_is_a_rate_limit_only_with_a_quota_hint(
    headers: dict[str, str], expected: type[Exception], *, is_graphql: bool
) -> None:
    """GitHub sends HTTP 403 for both limits and refusals; headers decide."""
    client = make_mock_app_client(
        ("example",), lambda _request: httpx2.Response(403, headers=headers)
    )
    try:
        with pytest.raises(expected):
            await (
                client.execute_graphql("example", "query { viewer }")
                if is_graphql
                else client.get_rest("example", "/repos/example/project")
            )
    finally:
        await client.close()
