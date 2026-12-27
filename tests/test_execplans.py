"""Test plan matching, branch bounds, quota and diagnostics of the plan lookup."""

import contextlib
import itertools
import json
import logging
import typing as typ
from unittest import mock

import httpx2
import pytest
from diagnostic_assertions import drain
from studio_support import app_transport, linked_reader
from test_github_pr_support import make_installation_payload

from ishiban.github_app_config import GitHubAppAuthError, GitHubRateLimitError
from ishiban.github_app_http import GitHubRateLimitSnapshot
from ishiban.github_app_transport import GitHubGraphQLResponse
from ishiban.storage.remote_cache_clock import CacheClock
from ishiban.studio_execplan import ExecPlans, reports_failed_storage
from ishiban.studio_service import StudioService, StudioServiceConfig

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.studio_responses import StudioResponse

LOGGER_NAME = "ishiban.studio_execplan"
MAIN = "f" * 40


def _response(repository: dict[str, object], **extra: object) -> GitHubGraphQLResponse:
    """Wrap repository fields as GitHub answers for ``a/b``.

    Returns
    -------
    GitHubGraphQLResponse
        For example, ``extra`` can add top-level ``errors``.
    """
    body = {"data": {"repository": {"nameWithOwner": "a/b", **repository}}, **extra}
    return GitHubGraphQLResponse(
        json.dumps(body).encode(), GitHubRateLimitSnapshot(remaining=42)
    )


def _ref(name: str, oid: str) -> dict[str, object]:
    """Describe one branch head.

    Returns
    -------
    dict
        For example, ``_ref("main", "f" * 40)``.
    """
    return {"name": name, "target": {"oid": oid}}


def _github(
    branches: cabc.Mapping[str, str],
    plans: cabc.Mapping[str, str],
    *,
    object_type: str | None = None,
) -> tuple[mock.AsyncMock, list[str]]:
    """Script a repository from its branch heads and one plan file per commit.

    Returns
    -------
    tuple
        A transport mock and the commits whose plan directory was listed.
    """
    listed: list[str] = []

    def answer(
        _owner: str, _query: str, *, variables: dict[str, str]
    ) -> GitHubGraphQLResponse:
        """Answer the branch query, or the directory listing of one commit.

        Returns
        -------
        GitHubGraphQLResponse
            The frame for the requested operation.
        """
        if "expression" not in variables:
            refs = list(itertools.starmap(_ref, branches.items()))
            return _response({
                "dashed": {"nodes": refs},
                "dotted": {"nodes": []},
                "main": _ref("main", MAIN),
            })
        commit = variables["expression"].split(":")[0]
        listed.append(commit)
        entries = [{"name": plans[commit], "type": "blob"}] if commit in plans else []
        directory: dict[str, object] = {"entries": entries}
        if object_type is not None:
            directory = {"__typename": object_type}
            if object_type == "Tree":
                directory["entries"] = entries
        return _response({"object": directory})

    return mock.AsyncMock(execute_graphql=mock.AsyncMock(side_effect=answer)), listed


async def _ask(
    github: mock.AsyncMock, record_quota: mock.AsyncMock | None = None
) -> StudioResponse:
    """Look up task 1.2.3 of ``a/b`` through a scripted transport.

    Returns
    -------
    StudioResponse
        The lookup's answer.
    """
    plans = ExecPlans(
        record_quota or mock.AsyncMock(),
        typ.cast("GitHubAppTransport", github),
        "a/b",
        CacheClock().read,
    )
    return await plans.ask_github("w", "1.2.3")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stem", "is_match"),
    [
        ("1-2-3", True),
        ("1-2-3-deliver", True),
        ("1.2.3-deliver", True),
        ("roadmap-1-2-3-x", True),
        ("feature/1-2-3-x", True),
        ("1-2-3-4th-review", True),
        ("1-2-30", False),
        ("1-2-3-4-plan", False),
        ("1.2.3.4", False),
        ("1-2-3rd", False),
        ("1-2", False),
        ("fix-1-2-3", False),
    ],
)
async def test_the_whole_leading_identifier_must_match(
    stem: str, *, is_match: bool
) -> None:
    """Branches and filenames follow the same rule, so 1.2.3 never opens 1.2.3.4."""
    branch = "a" * 40
    github, listed = _github({stem: branch}, {MAIN: f"{stem}.md"})
    response = await _ask(github)
    assert listed == ([branch, MAIN] if is_match else [MAIN]), "Branch matching."
    assert (response.payload["plan"] is not None) is is_match, "Filename matching."


@pytest.mark.asyncio
async def test_only_three_matching_branches_are_searched_before_main() -> None:
    """Bound the requests, even when a fourth branch holds the plan."""
    branches: dict[str, str] = {f"1-2-3-{letter}": letter * 40 for letter in "abcd"}
    github, listed = _github(branches, {"d" * 40: "1-2-3-plan.md"})
    response = await _ask(github)
    assert listed == ["a" * 40, "b" * 40, "c" * 40, MAIN], "Skip the fourth branch."
    assert response.payload["plan"] is None, "The fourth branch is out of bounds."


@pytest.mark.asyncio
async def test_a_blob_at_the_plan_directory_path_has_no_plan() -> None:
    """A non-tree Git object is an empty shared directory for ExecPlans."""
    github, listed = _github({}, {}, object_type="Blob")
    response = await _ask(github)
    assert listed == [MAIN], "List the main plan directory."
    assert response.payload["plan"] is None, "A Blob has no direct plan files."


@pytest.mark.asyncio
async def test_every_answer_records_the_quota() -> None:
    """Each GraphQL request spends points, so each answer is recorded."""
    github, _ = _github({}, {})
    record_quota = mock.AsyncMock()
    await _ask(github, record_quota)
    assert (
        record_quota.await_args_list
        == [mock.call(GitHubRateLimitSnapshot(remaining=42))] * 2
    ), "Record after the branch query and after the listing."


@pytest.mark.asyncio
async def test_the_service_stores_the_quota_that_a_lookup_used(
    tmp_path: pathlib.Path,
) -> None:
    """The next repository list shows the points left after a plan lookup."""
    no_branches: dict[str, object] = {"nodes": []}
    empty = {"dashed": no_branches, "dotted": no_branches, "main": _ref("main", MAIN)}

    def answer(_request: httpx2.Request) -> httpx2.Response:
        """Answer each query without branches or plans, and with a quota.

        Returns
        -------
        httpx2.Response
            An empty repository and 4321 remaining points.
        """
        return httpx2.Response(
            200,
            headers={"x-ratelimit-remaining": "4321"},
            content=_response({**empty, "object": None}).body,
        )

    installations = [make_installation_payload(101, "a")]
    config = StudioServiceConfig(
        "w",
        "a",
        tmp_path,
        transport_factory=lambda: app_transport(installations, answer),
        lody_reader=linked_reader("a/b"),
    )
    studio = StudioService(config)
    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(studio.close)
        await studio.initialize()
        await studio.discover_repositories()
        before = await studio.get_repositories()
        response = await studio.get_execplan("a/b", "1.2.3")
        after = await studio.get_repositories()
    remaining = [
        typ.cast("list[dict[str, object]]", read.payload["repositories"])[0][
            "graphqlRemaining"
        ]
        for read in (before, after)
    ]
    assert response.result == "found", "Finding no plan is a successful lookup."
    assert remaining == [None, 4321], "Only the lookup reports a quota."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "quota", "category"),
    [
        (_response({}, errors=[{"message": "secret"}]), None, "protocol"),
        (_response({}, errors=[{"type": "RATE_LIMITED"}]), None, "rate_limited"),
        (TimeoutError(), None, "deadline"),
        (GitHubAppAuthError("secret"), None, "auth"),
        (GitHubRateLimitError("secret"), None, "rate_limited"),
        (_response({}), TimeoutError("secret"), "storage"),
        (_response({}), OSError("secret"), "storage"),
    ],
    ids=[
        "graphql-errors",
        "graphql-limit",
        "timeout",
        "auth",
        "rate-limit",
        "slow-write",
        "write",
    ],
)
async def test_a_failed_lookup_is_unavailable_and_logged(
    caplog: pytest.LogCaptureFixture,
    outcome: object,
    quota: Exception | None,
    category: str,
) -> None:
    """One warning names a fixed category and nothing about the request.

    A failed quota write is a storage failure, even when it timed out.
    """
    github = mock.AsyncMock(execute_graphql=mock.AsyncMock(side_effect=[outcome]))
    record_quota = mock.AsyncMock(side_effect=quota)
    response = await reports_failed_storage(_ask)(github, record_quota)
    drain()
    assert response.result == "unavailable", "A failure is not an absence."
    records = [r for r in caplog.records if r.name == LOGGER_NAME]
    assert [(r.levelno, r.getMessage()) for r in records] == [
        (logging.WARNING, f"Studio plan lookup unavailable category={category}")
    ], "Log exactly one bounded warning."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("plans", "outcome"), [({MAIN: "1-2-3.md"}, "found"), ({}, "absent")]
)
async def test_an_answered_lookup_logs_its_outcome(
    caplog: pytest.LogCaptureFixture, plans: dict[str, str], outcome: str
) -> None:
    """Debug records tell a found plan from a confirmed absence."""
    github, _ = _github({}, plans)
    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        await _ask(github)
        drain()
    records = [r for r in caplog.records if r.name == LOGGER_NAME]
    assert [r.getMessage() for r in records] == [
        f"Studio plan lookup outcome={outcome}"
    ], "Name the outcome without the repository or task."
