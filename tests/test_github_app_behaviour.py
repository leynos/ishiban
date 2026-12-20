"""Behavioural acceptance tests for the GitHub App installation transport."""

import asyncio
import dataclasses as dc
import logging

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from test_github_pr_support import (
    TEST_RSA_KEY,
    make_alias_graphql_handler,
    make_github_app_mock_transport,
    make_installation_payload,
)

from ishiban.github_app_config import GitHubAppConfig
from ishiban.github_app_transport import GitHubAppTransport
from ishiban.github_pr import PullRequestLookupResult, read_pull_requests
from tests.diagnostic_assertions import drain

scenarios("features/github_app_transport.feature")


@dc.dataclass(slots=True)
class _ScenarioContext:
    """Hold per-scenario mock installations, tokens, and lookup outcome."""

    owners: dict[str, int]
    urls: list[str]
    requests_seen: list[tuple[str, set[str]]]
    tokens_issued: list[str]
    lookup: PullRequestLookupResult | None = None


def _run_scenario_lookup(ctx: _ScenarioContext) -> PullRequestLookupResult:
    """Run ``read_pull_requests`` through a mocked transport and close it.

    Returns
    -------
    PullRequestLookupResult
        Lookup result across ``ctx.urls``.
    """
    installations = [
        make_installation_payload(install_id, owner)
        for owner, install_id in ctx.owners.items()
    ]

    def mint_token(install_id: str) -> str:
        """Issue and record a synthetic secret token for redaction checks.

        Returns
        -------
        str
            Synthetic ``ghs_`` installation token.
        """
        token = f"ghs_bdd_secret_{install_id}"
        ctx.tokens_issued.append(token)
        return token

    api_handler = make_alias_graphql_handler(ctx.requests_seen, title_prefix="PR for ")

    async def _execute() -> PullRequestLookupResult:
        """Execute one bounded lookup and close the mocked transport.

        Returns
        -------
        PullRequestLookupResult
            Lookup outcome for ``ctx.urls``.
        """
        transport = GitHubAppTransport(
            GitHubAppConfig(app_id=6169224),
            TEST_RSA_KEY,
            http_transport=make_github_app_mock_transport(
                installations, token_factory=mint_token, api_handler=api_handler
            ),
        )
        try:
            return await read_pull_requests(ctx.urls, transport=transport.read_pr_batch)
        finally:
            await transport.close()

    return asyncio.run(_execute())


@pytest.fixture
def scenario_ctx() -> _ScenarioContext:
    """Create fresh per-scenario state for BDD execution.

    Returns
    -------
    _ScenarioContext
        Mutable scenario state container.
    """
    return _ScenarioContext(owners={}, urls=[], requests_seen=[], tokens_issued=[])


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


@then("each GraphQL request uses only the matching installation token")
def _then_each_request_matches_install(scenario_ctx: _ScenarioContext) -> None:
    """Assert strict owner-to-installation isolation."""
    assert len(scenario_ctx.requests_seen) == 2, (
        "Two owners must produce two separate GraphQL requests."
    )
    for auth, owners in scenario_ctx.requests_seen:
        assert len(owners) == 1, "Each GraphQL request must target one owner only."
        owner = next(iter(owners))
        expected_id = scenario_ctx.owners[owner]
        assert auth == f"Bearer ghs_bdd_secret_{expected_id}", (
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


@then("no diagnostic warning contains tokens, keys, or repository URLs")
def _then_no_secrets_logged(
    scenario_ctx: _ScenarioContext, caplog: pytest.LogCaptureFixture
) -> None:
    """Assert captured logs never contain tokens, PEM headers, or PR URLs."""
    drain()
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
