"""Check installation discovery, partial categories and bounded App batches."""

import asyncio
import json
import re

import httpx2
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_github_pr_support import (
    TEST_RSA_KEY,
    future_expires_iso,
    make_alias_graphql_handler,
    make_github_app_mock_transport,
    make_installation_payload,
)

from ishiban.github_app_auth import InstallationTokenManager
from ishiban.github_app_config import GitHubAppConfig, GitHubNotInstalledError
from ishiban.github_app_transport import GitHubAppTransport
from ishiban.github_pr import read_pull_requests


@pytest.mark.asyncio
async def test_discovery_routes_an_owner_on_the_second_installation_page() -> None:
    """An owner after the first 100 installations must be discovered and routed."""
    pages: list[str] = []
    first_page = [
        make_installation_payload(index + 1, f"owner-{index}") for index in range(100)
    ]
    final_page = [make_installation_payload(202, "late-owner")]

    def handler(request: httpx2.Request) -> httpx2.Response:
        """Return two synthetic installation pages without contacting GitHub.

        Returns
        -------
        httpx2.Response
            First or final installation page.
        """
        pages.append(str(request.url))
        if request.url.params.get("page") == "2":
            return httpx2.Response(200, json=final_page)
        return httpx2.Response(200, json=first_page)

    async with httpx2.AsyncClient(
        base_url="https://api.github.com", transport=httpx2.MockTransport(handler)
    ) as client:
        manager = InstallationTokenManager(
            GitHubAppConfig(app_id=6169224), TEST_RSA_KEY, client=client
        )
        installations = await manager.list_installations()
        assert len(installations) == 101, "Discovery must follow the second page."
        assert await manager.resolve_installation_id("late-owner") == 202, (
            "A later-page owner must route under its own installation."
        )
        assert len(pages) == 2, "A full page must trigger one continuation request."


@pytest.mark.asyncio
async def test_configured_installation_pin_does_not_authorize_foreign_owner() -> None:
    """A configured installation ID cannot substitute for owner discovery."""
    async with httpx2.AsyncClient(
        base_url="https://api.github.com",
        transport=make_github_app_mock_transport((
            make_installation_payload(101, "leynos"),
        )),
    ) as client:
        manager = InstallationTokenManager(
            GitHubAppConfig(app_id=6169224, installation_id=101),
            TEST_RSA_KEY,
            client=client,
        )
        assert await manager.resolve_installation_id("leynos") == 101, (
            "A verified owner must still use the configured installation."
        )
        with pytest.raises(GitHubNotInstalledError):
            await manager.resolve_installation_id("foreign-owner")


@pytest.mark.asyncio
async def test_mixed_lookup_preserves_not_installed_category_and_valid_sibling() -> (
    None
):
    """Missing owner routing must remain visible beside an accessible PR."""
    seen: list[tuple[str, set[str]]] = []
    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            (make_installation_payload(101, "leynos"),),
            api_handler=make_alias_graphql_handler(seen),
        ),
    )
    good = "https://github.com/leynos/ishiban/pull/1"
    missing = "https://github.com/foreign/other/pull/2"
    try:
        result = await read_pull_requests(
            [good, missing], transport=transport.read_pr_batch
        )
        assert good in result.records, "Installed sibling PR facts must survive."
        assert missing not in result.records, "Uninstalled PR must remain unknown."
        assert result.is_partial, "The mixed lookup must be explicitly partial."
        assert result.failure == "not_installed", (
            "The partial result must retain the fixed routing failure category."
        )
        assert seen == [("Bearer ghs_mock_101", {"leynos"})], (
            "Uninstalled owners must never trigger an installation GraphQL request."
        )
    finally:
        await transport.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "category"),
    [(401, "auth"), (429, "rate_limited"), (502, "http")],
)
async def test_partial_installed_group_retains_fixed_failure_category(
    status: int, category: str
) -> None:
    """One failing installation must not erase a successful sibling or category."""
    seen: list[tuple[str, set[str]]] = []
    echo = make_alias_graphql_handler(seen)

    def graphql(request: httpx2.Request) -> httpx2.Response:
        """Reject only the second owner's installation token.

        Returns
        -------
        httpx2.Response
            Fixed HTTP failure or accessible GraphQL fixture data.
        """
        if request.headers["authorization"] == "Bearer ghs_mock_202":
            return httpx2.Response(status, headers={"Retry-After": "5"})
        return echo(request)

    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            (
                make_installation_payload(101, "leynos"),
                make_installation_payload(202, "df12"),
            ),
            api_handler=graphql,
        ),
    )
    good = "https://github.com/leynos/ishiban/pull/1"
    failed = "https://github.com/df12/project/pull/2"
    try:
        result = await read_pull_requests(
            [good, failed], transport=transport.read_pr_batch
        )
        assert good in result.records, (
            "Accessible PR data must survive a sibling failure."
        )
        assert failed not in result.records, (
            "Failed installation facts must remain unknown."
        )
        assert result.is_partial, "A failed installation must mark the lookup partial."
        assert result.failure == category, (
            "Partial results must retain the fixed failure category."
        )
    finally:
        await transport.close()


@settings(max_examples=20, deadline=None)
@given(count=st.integers(min_value=1, max_value=90))
def test_direct_batch_has_at_most_forty_pr_selections_property(count: int) -> None:
    """Direct batch callers preserve all aliases without oversized GraphQL queries."""
    query_sizes: list[int] = []
    seen: list[tuple[str, set[str]]] = []
    echo = make_alias_graphql_handler(seen)

    def graphql(request: httpx2.Request) -> httpx2.Response:
        """Count selections in one synthetic GraphQL request.

        Returns
        -------
        httpx2.Response
            Echoed PR data for the bounded selection.
        """
        query = json.loads(request.content)["query"]
        size = len(re.findall(r"\bp[0-9]+:repository\(", query))
        query_sizes.append(size)
        assert size <= 40, "Each direct primitive query must contain at most 40 PRs."
        return echo(request)

    async def execute() -> None:
        """Read one generated direct batch and compare every caller alias."""
        transport = GitHubAppTransport(
            GitHubAppConfig(app_id=6169224),
            TEST_RSA_KEY,
            http_transport=make_github_app_mock_transport(
                (make_installation_payload(101, "leynos"),), api_handler=graphql
            ),
        )
        urls = [
            f"https://github.com/leynos/repo-{index}/pull/{index + 1}"
            for index in range(count)
        ]
        try:
            result, code = await transport.read_pr_batch(urls)
            assert code == 0, "Installed generated URLs must be complete."
            assert set(result.data or {}) == {f"p{index}" for index in range(count)}, (
                "Splitting direct batches must preserve every original alias."
            )
            for index in range(count):
                repo = (result.data or {})[f"p{index}"]
                assert repo is not None, "Each alias must decode a repository."
                pr = repo.pull_request
                assert pr is not None, "Each alias must decode a pull request."
                assert f"leynos/repo-{index}" in (pr.title or ""), (
                    "Each alias must stay paired with its original repository."
                )
            assert sum(query_sizes) == count, "Every PR must be selected once."
        finally:
            await transport.close()

    asyncio.run(execute())


@pytest.mark.asyncio
async def test_concurrent_401_refreshes_share_one_new_installation_token() -> None:
    """Requests rejected under one token must coalesce their replacement mint."""
    mint_count = 0
    wall_now = 1_800_000_000.0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        """Mint synthetic token generations while letting callers overlap.

        Returns
        -------
        httpx2.Response
            One new synthetic token for each mint request.
        """
        nonlocal mint_count
        mint_count += 1
        await asyncio.sleep(0)
        return httpx2.Response(
            201,
            json={
                "token": f"ghs_generation_{mint_count}",
                "expires_at": future_expires_iso(base_epoch=wall_now),
            },
        )

    async with httpx2.AsyncClient(
        base_url="https://api.github.com", transport=httpx2.MockTransport(handler)
    ) as client:
        manager = InstallationTokenManager(
            GitHubAppConfig(app_id=6169224),
            TEST_RSA_KEY,
            client=client,
            clock=lambda: wall_now,
        )
        assert await manager.get_token(101) == "ghs_generation_1", (
            "The initial token establishes the rejected generation."
        )
        refreshed = await asyncio.gather(
            *(manager.get_token(101, force_refresh=True) for _ in range(8))
        )
        assert refreshed == ["ghs_generation_2"] * 8, (
            "Concurrent 401 callers must share one replacement token."
        )
        assert mint_count == 2, "Only one refresh may mint after the rejected token."


@pytest.mark.asyncio
async def test_delayed_401_reuses_refreshed_generation_through_transport() -> None:
    """A delayed 401 from an older token must reuse the newer minted generation."""
    mint_count = 0
    warmed = False
    first_401_seen = asyncio.Event()
    second_401_release = asyncio.Event()
    auth_calls = 0

    async def api_handler(request: httpx2.Request) -> httpx2.Response:
        """Hold one generation-1 401 until another request refreshes to generation 2.

        Returns
        -------
        httpx2.Response
            Discovery, token mint, or GraphQL response for the synthetic test.
        """
        nonlocal mint_count, auth_calls
        if request.url.path == "/app/installations":
            return httpx2.Response(200, json=[make_installation_payload(101, "leynos")])
        if request.url.path.endswith("/access_tokens"):
            mint_count += 1
            return httpx2.Response(
                201,
                json={
                    "token": f"ghs_generation_{mint_count}",
                    "expires_at": future_expires_iso(),
                },
            )
        auth = request.headers.get("Authorization", "")
        if warmed and auth == "Bearer ghs_generation_1":
            auth_calls += 1
            if auth_calls == 1:
                first_401_seen.set()
                return httpx2.Response(401, json={"message": "expired"})
            await second_401_release.wait()
            return httpx2.Response(401, json={"message": "expired"})
        if first_401_seen.is_set():
            second_401_release.set()
        return httpx2.Response(200, json={"data": {}})

    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=httpx2.MockTransport(api_handler),
    )
    try:
        # Warm generation 1 before launching both overlapping requests.
        await transport.execute_graphql("leynos", "query { viewer { login } }")
        warmed = True
        await asyncio.gather(
            transport.execute_graphql("leynos", "query { viewer { login } }"),
            transport.execute_graphql("leynos", "query { viewer { login } }"),
        )
        assert mint_count == 2, (
            "The delayed generation-1 401 must reuse generation 2 without reminting."
        )
    finally:
        await transport.close()
