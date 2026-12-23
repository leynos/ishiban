"""Batch helpers partition owners and merge installation results in order."""

import asyncio

import pytest

from ishiban.github_app_batch import (
    graphql_path,
    group_urls_by_installation,
    merge_group_result,
)
from ishiban.github_app_config import GitHubNotInstalledError
from ishiban.github_app_http import GitHubError, GitHubRepository, GitHubResult

_INSTALLED = {"one": 101, "two": 102}


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        ("https://api.github.com", "/graphql"),
        ("https://api.github.com/", "/graphql"),
        ("https://ghe.example/api/v3", "https://ghe.example/api/graphql"),
        ("https://ghe.example:8443/api/v3/", "https://ghe.example:8443/api/graphql"),
    ],
)
def test_graphql_path_follows_the_rest_base(base: str, expected: str) -> None:
    """Enterprise REST prefixes select the sibling GraphQL endpoint."""
    assert graphql_path(base) == expected, "Use the endpoint GitHub documents."


async def _resolve(owner: str) -> int:
    """Resolve two installed owners after yielding, as a real lookup does.

    Returns
    -------
    int
        Synthetic installation ID.

    Raises
    ------
    GitHubNotInstalledError
        For any owner without an installation.
    """
    await asyncio.sleep(0)
    if owner not in _INSTALLED:
        message = "not installed"
        raise GitHubNotInstalledError(message)
    return _INSTALLED[owner]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("owners", "indexes", "is_missing"),
    [
        (("one", "absent", "two", "one"), {101: (0, 3), 102: (2,)}, True),
        (("two", "one"), {102: (0,), 101: (1,)}, False),
    ],
    ids=["one-uninstalled", "all-installed"],
)
async def test_grouping_keeps_request_indexes_and_reports_uninstalled(
    owners: tuple[str, ...], indexes: dict[int, tuple[int, ...]], *, is_missing: bool
) -> None:
    """Interleaved owners share a group without renumbering their aliases."""
    urls = [f"https://github.com/{owner}/project/pull/1" for owner in owners]
    groups, has_uninstalled = await group_urls_by_installation(urls, _resolve)
    assert groups == {
        key: [(index, urls[index]) for index in members]
        for key, members in indexes.items()
    }, "Each alias must keep the index and URL of its original request."
    assert has_uninstalled is is_missing, "Report exactly the skipped owners."


def test_merge_accumulates_siblings_and_keeps_the_first_failure() -> None:
    """Later groups add facts without replacing the first partial category."""
    data: dict[str, GitHubRepository | None] = {}
    errors: list[GitHubError] = []
    error = GitHubError()
    failure = merge_group_result(data, errors, GitHubResult(data={"p0": None}))
    assert failure is None, "A complete group has no failure category."
    for alias, category in (("p1", "rate_limited"), ("p2", "protocol")):
        failure = merge_group_result(
            data,
            errors,
            GitHubResult(data={alias: None}, errors=[error], partial_failure=category),
            group_failure=failure,
        )
    assert failure == "rate_limited", "The first category must be retained."
    assert set(data) == {"p0", "p1", "p2"}, "Every sibling must survive."
    assert errors == [error, error], "Every error marker must survive."
    assert merge_group_result(data, errors, GitHubResult(data=None)) is None, (
        "An empty group must merge without inventing a failure."
    )
