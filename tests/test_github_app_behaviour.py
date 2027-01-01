"""Behavioural acceptance tests for the GitHub App installation transport."""

import asyncio
import dataclasses as dc
import logging
import typing as typ

import httpx2
import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from simulated_github import simulated_app, simulated_transport

from ishiban.github_pr import (
    BATCH_CONCURRENCY,
    PullRequestLookupResult,
    read_pull_requests,
)

if typ.TYPE_CHECKING:
    import pathlib

scenarios("features/github_app_transport.feature")


@dc.dataclass(slots=True)
class _ScenarioContext:
    """Hold per-scenario mock installations, tokens, and lookup outcome."""

    directory: pathlib.Path
    owners: dict[str, int]
    urls: list[str]
    requests_seen: list[tuple[int, set[str]]]
    tokens_issued: list[str]
    lookup: PullRequestLookupResult | None = None
    request_statuses: list[int] = dc.field(default_factory=list)
    rate_limit_after_requests: int | None = None


def _run_scenario_lookup(ctx: _ScenarioContext) -> PullRequestLookupResult:
    """Run ``read_pull_requests`` through a loopback transport and close it.

    Returns
    -------
    PullRequestLookupResult
        Lookup result across ``ctx.urls``.
    """

    async def _execute() -> PullRequestLookupResult:
        """Execute one bounded lookup and close the loopback transport.

        Returns
        -------
        PullRequestLookupResult
            Lookup outcome for ``ctx.urls``.
        """
        transport = simulated_transport(endpoint)
        try:
            return await read_pull_requests(ctx.urls, transport=transport.read_pr_batch)
        finally:
            await transport.close()

    with simulated_app(
        ctx.directory,
        ctx.owners,
        rate_limit_after_requests=ctx.rate_limit_after_requests,
    ) as endpoint:
        lookup = asyncio.run(_execute())
        with httpx2.Client(base_url=endpoint, trust_env=False) as client:
            calls = client.get("/_simulation/calls").json()
        ctx.requests_seen = [(row["installation"], set(row["owners"])) for row in calls]
        ctx.request_statuses = [row["status"] for row in calls]
        ctx.tokens_issued = [
            f"ghs_bdd_secret_{number}" for number in ctx.owners.values()
        ]
        return lookup


@pytest.fixture
def scenario_ctx(tmp_path: pathlib.Path) -> _ScenarioContext:
    """Create fresh per-scenario state for BDD execution.

    Returns
    -------
    _ScenarioContext
        Mutable scenario state container.
    """
    return _ScenarioContext(
        directory=tmp_path, owners={}, urls=[], requests_seen=[], tokens_issued=[]
    )


@given(
    parsers.parse(
        'a configured GitHub App with installations for owners "{first}" and "{second}"'
    )
)
def _given_two_installations(
    scenario_ctx: _ScenarioContext, first: str, second: str
) -> None:
    """Configure installations for two owners."""
    scenario_ctx.owners = {first.lower(): 101, second.lower(): 202}


@given(parsers.parse('a configured GitHub App installed only for owner "{owner}"'))
def _given_one_installation(scenario_ctx: _ScenarioContext, owner: str) -> None:
    """Configure a single installation."""
    scenario_ctx.owners = {owner.lower(): 101}


@given(parsers.parse('{count:d} pull requests exist for owner "{owner}"'))
def _given_many_prs_for_owner(
    scenario_ctx: _ScenarioContext, count: int, owner: str
) -> None:
    """Populate enough PR URLs to span multiple GraphQL request batches."""
    scenario_ctx.urls = [
        f"https://github.com/{owner}/project/pull/{number}"
        for number in range(1, count + 1)
    ]


@given("the simulator rate limits after one successful PR batch")
def _given_rate_limit_after_first_batch(scenario_ctx: _ScenarioContext) -> None:
    """Configure the loopback API to refuse its second PR batch."""
    scenario_ctx.rate_limit_after_requests = 1


@given("pull requests exist across both installations")
def _given_prs_across_both(scenario_ctx: _ScenarioContext) -> None:
    """Populate PR URLs spanning both configured owners."""
    scenario_ctx.urls = [
        f"https://github.com/{owner}/project/pull/{idx + 1}"
        for idx, owner in enumerate(scenario_ctx.owners)
    ]


@when("Ishiban reads pull-request metadata for both owners")
def _when_read_both(
    scenario_ctx: _ScenarioContext, caplog: pytest.LogCaptureFixture
) -> None:
    """Execute read_pull_requests through the GitHub App transport."""
    caplog.set_level(logging.WARNING)
    scenario_ctx.lookup = _run_scenario_lookup(scenario_ctx)


@when(
    parsers.parse(
        'Ishiban reads pull-request metadata for "{installed}" '
        'and uninstalled owner "{missing}"'
    )
)
def _when_read_mixed(
    scenario_ctx: _ScenarioContext,
    installed: str,
    missing: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Execute read_pull_requests with one installed and one uninstalled owner."""
    caplog.set_level(logging.WARNING)
    scenario_ctx.urls = [
        f"https://github.com/{installed}/ishiban/pull/10",
        f"https://github.com/{missing}/other/pull/99",
    ]
    scenario_ctx.lookup = _run_scenario_lookup(scenario_ctx)


@when("Ishiban reads pull-request metadata for these requests")
def _when_read_many(scenario_ctx: _ScenarioContext) -> None:
    """Execute the batched lookup through the loopback GitHub App."""
    scenario_ctx.lookup = _run_scenario_lookup(scenario_ctx)


@then("each GraphQL request uses only the matching installation token")
def _then_each_request_matches_install(scenario_ctx: _ScenarioContext) -> None:
    """Assert strict owner-to-installation isolation."""
    assert len(scenario_ctx.requests_seen) == 2, (
        "Two owners must produce two separate GraphQL requests."
    )
    for installation, owners in scenario_ctx.requests_seen:
        assert len(owners) == 1, "Each GraphQL request must target one owner only."
        owner = next(iter(owners))
        expected_id = scenario_ctx.owners[owner]
        assert installation == expected_id, (
            "GraphQL request must authorize with the matching installation token."
        )


@then("pull-request titles and default branches are returned for every repository")
def _then_all_returned(scenario_ctx: _ScenarioContext) -> None:
    """Assert every PR URL received a title and default branch."""
    lookup = scenario_ctx.lookup
    assert lookup is not None, "Lookup result must be populated."
    assert lookup.is_partial is False, "Complete lookup must not be partial."
    for url in scenario_ctx.urls:
        record = lookup.records[url]
        assert record.title is not None, "Each PR must include a title."
        assert record.title.startswith("PR for "), "PR title must match mocked payload."
        assert record.default_branch_name == "main", "Default branch must be decoded."


@then(parsers.parse('pull-request metadata for "{installed}" is returned'))
def _then_installed_returned(scenario_ctx: _ScenarioContext, installed: str) -> None:
    """Assert accessible sibling PR is preserved."""
    lookup = scenario_ctx.lookup
    assert lookup is not None, "Lookup result must be populated."
    matching = [url for url in scenario_ctx.urls if f"/{installed}/" in url]
    assert matching, "Installed owner URL must be present in scenario URLs."
    assert matching[0] in lookup.records, (
        "Installed owner PR metadata must be preserved."
    )


@then("the lookup is marked partial")
def _then_lookup_partial(scenario_ctx: _ScenarioContext) -> None:
    """Assert partial flag is set when one owner is uninstalled."""
    lookup = scenario_ctx.lookup
    assert lookup is not None, "Lookup result must be populated."
    assert lookup.is_partial is True, "Uninstalled owner must mark lookup as partial."


@then("pull-request facts from the first batch are returned")
def _then_first_batch_is_returned(scenario_ctx: _ScenarioContext) -> None:
    """Retain all 40 facts fetched before the refusal."""
    lookup = scenario_ctx.lookup
    assert lookup is not None, "Lookup result must be populated."
    first_batch = scenario_ctx.urls[:40]
    assert len(first_batch) == 40, "The first query must reach the batch limit."
    assert set(first_batch) <= set(lookup.records), (
        "Facts from the successful batch must survive the rate limit."
    )
    assert len(lookup.records) == 40, "The refused batch must add no PR facts."


@then(parsers.parse('the lookup is partial with failure "{failure}"'))
def _then_partial_failure(scenario_ctx: _ScenarioContext, failure: str) -> None:
    """Assert a rate-limited lookup keeps its fixed failure category."""
    lookup = scenario_ctx.lookup
    assert lookup is not None, "Lookup result must be populated."
    assert lookup.is_partial is True, "The lookup must remain explicitly partial."
    assert lookup.failure == failure, "The failure category must be preserved."


@then("no batch starts after the refused ones")
def _then_only_requests_through_refusal_are_seen(
    scenario_ctx: _ScenarioContext,
) -> None:
    """Only batches that were already running may reach GitHub after a refusal."""
    first, *later = scenario_ctx.request_statuses
    assert first == 200, "The first batch succeeds."
    assert set(later) == {429}, "GitHub refuses every later batch."
    assert len(later) <= BATCH_CONCURRENCY, "The last three batches never start."


@then("no diagnostic warning contains tokens, keys, or repository URLs")
def _then_no_secrets_logged(
    scenario_ctx: _ScenarioContext, caplog: pytest.LogCaptureFixture
) -> None:
    """Assert captured logs never contain tokens, PEM headers, or PR URLs."""
    secrets = [
        *scenario_ctx.tokens_issued,
        *scenario_ctx.urls,
        "BEGIN RSA PRIVATE KEY",
        "BEGIN PRIVATE KEY",
    ]
    for record in caplog.records:
        text = record.getMessage()
        for secret in secrets:
            assert secret not in text, "Diagnostic warning leaked private data."
