"""Exercise branch-first plan discovery with a Simulacat GitHub App."""

import asyncio
import functools
import pathlib
import typing as typ

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from simulated_github import simulated_app, simulated_transport

from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_repositories import record_graphql_quota
from ishiban.studio_execplan import ExecPlans

if typ.TYPE_CHECKING:
    import collections.abc as cabc


scenarios("features/execplan.feature")


@pytest.fixture
def server(tmp_path: pathlib.Path) -> cabc.Iterator[str]:
    """Expose an isolated GitHub App until the scenario ends.

    Yields
    ------
    str
        Local simulator address.
    """
    with simulated_app(tmp_path, {"acme": 101}) as endpoint:
        yield endpoint


@given("a repository with a task branch and plans on main", target_fixture="repository")
def repository() -> str:
    """Select the simulated repository.

    Returns
    -------
    str
        Installation-scoped repository name.
    """
    return "acme/tools"


@when(
    parsers.parse('the operator looks up the plan for "{number}"'),
    target_fixture="result",
)
def lookup(
    server: str, repository: str, number: str, tmp_path: pathlib.Path
) -> dict[str, object]:
    """Drive discovery with a real HTTP client.

    Returns
    -------
    dict
        Verified response frame with an optional plan.
    """

    async def fetch() -> dict[str, object]:
        """Read the task plan and clean up both owned resources.

        Returns
        -------
        dict
            Scoped plan evidence.
        """
        cache = RemoteCacheStore(pathlib.Path(tmp_path, "cache"))
        await cache.initialize()
        github = simulated_transport(server)
        try:
            record_quota = functools.partial(record_graphql_quota, cache, repository)
            plans = ExecPlans(record_quota, github, repository, cache.clock.read)
            response = await plans.ask_github("w", number)
            assert response.result == "found", (
                "A confirmed absence is a successful read."
            )
            return response.payload
        finally:
            await github.close()
            await cache.close()

    return asyncio.run(fetch())


@then(parsers.parse('the matching plan comes from "{branch}"'))
def check_plan(result: dict[str, object], branch: str) -> None:
    """Reject near matches and link the exact commit that contained the plan."""
    plan = result["plan"]
    if branch == "absent":
        assert plan is None, "Never match a longer task number."
        return
    assert isinstance(plan, dict), "Expected a matching file."
    fields = typ.cast("dict[str, str]", plan)
    assert fields["branch"] == branch, "Prefer a matching branch before main."
    assert fields["commitOid"] == ("b" if branch == "main" else "a") * 40, (
        "Pin the checked revision."
    )
    expected = "1.2.4-plan.md" if branch == "main" else "1-2-3-deliver.md"
    assert fields["filename"] == expected, "Skip near matches in the same tree."
