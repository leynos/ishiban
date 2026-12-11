"""Verify bounded httpx2 GitHub App transport, partitioning, and error bounds."""

import asyncio
import json

import httpx2
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_github_pr_support import (
    TEST_RSA_KEY,
    make_alias_graphql_handler,
    make_github_app_mock_transport,
    make_installation_payload,
)

from ishiban.github_app_config import (
    GitHubAppAuthError,
    GitHubAppConfig,
    GitHubHTTPError,
    GitHubNotInstalledError,
    GitHubRateLimitError,
)
from ishiban.github_app_transport import MAX_GITHUB_BYTES, GitHubAppTransport
from ishiban.protocol import ProtocolError

_SINGLE_INSTALL = (make_installation_payload(10, "leynos"),)


@pytest.mark.asyncio
async def test_graphql_retries_once_on_401_then_succeeds() -> None:
    """A single 401 triggers one forced token re-mint and succeeds on retry."""
    token_seq = 0
    graphql_calls = 0

    def next_token(_install_id: str) -> str:
        """Issue distinct sequential bearer tokens.

        Returns
        -------
        str
            Sequential installation token string.
        """
        nonlocal token_seq
        token_seq += 1
        return f"ghs_seq_{token_seq}"

    def api_handler(request: httpx2.Request) -> httpx2.Response:
        """Reject the first installation token with 401 and accept the re-minted one.

        Returns
        -------
        httpx2.Response
            HTTP 401 on first token, HTTP 200 JSON on refreshed token.
        """
        nonlocal graphql_calls
        graphql_calls += 1
        if request.headers["authorization"] == "Bearer ghs_seq_1":
            return httpx2.Response(401, json={"message": "Bad credentials"})
        return httpx2.Response(
            200,
            headers={"X-RateLimit-Remaining": "12499", "X-RateLimit-Reset": "1900"},
            json={"data": {"viewer": "ok"}},
        )

    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            _SINGLE_INSTALL, token_factory=next_token, api_handler=api_handler
        ),
    )
    try:
        discovered = await transport.list_installations()
        assert len(discovered) == 1, "Transport must expose discovered installations."
        response = await transport.execute_graphql("leynos", "query { viewer }")
        assert json.loads(response.body) == {"data": {"viewer": "ok"}}, (
            "Retried GraphQL call must return decoded payload."
        )
        assert response.rate_limit.remaining == 12499, (
            "Rate-limit remaining header must be parsed."
        )
        assert response.rate_limit.reset_at == "1900", (
            "Rate-limit reset header must be parsed."
        )
        assert token_seq == 2, "401 must trigger one forced re-mint."
        assert graphql_calls == 2, "401 retry must execute exactly once."
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_double_401_fails_closed_with_auth_error() -> None:
    """Two consecutive 401 responses raise GitHubAppAuthError without looping."""
    graphql_calls = 0

    def api_handler(_request: httpx2.Request) -> httpx2.Response:
        """Reject every GraphQL request with HTTP 401.

        Returns
        -------
        httpx2.Response
            HTTP 401 rejection payload.
        """
        nonlocal graphql_calls
        graphql_calls += 1
        return httpx2.Response(401, json={"message": "Bad credentials"})

    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            _SINGLE_INSTALL, api_handler=api_handler
        ),
    )
    try:
        with pytest.raises(GitHubAppAuthError):
            await transport.execute_graphql("leynos", "query { viewer }")
        assert graphql_calls == 2, "At most one retry on 401 is permitted."
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_streaming_byte_ceiling_rejects_oversized_response() -> None:
    """A response exceeding MAX_GITHUB_BYTES raises ProtocolError."""
    oversized = b"{" + b" " * MAX_GITHUB_BYTES + b"}"
    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            _SINGLE_INSTALL,
            api_handler=lambda _req: httpx2.Response(200, content=oversized),
        ),
    )
    try:
        with pytest.raises(ProtocolError):
            await transport.execute_graphql("leynos", "query { viewer }")
    finally:
        await transport.close()


def _rest_api_handler(request: httpx2.Request) -> httpx2.Response:
    """Handle conditional REST, rate-limit, and HTTP 502 endpoints.

    Returns
    -------
    httpx2.Response
        Scripted REST response for the requested path.
    """
    path = request.url.path
    if path == "/repos/leynos/ishiban/issues":
        if request.headers.get("if-none-match") == 'W/"abc"':
            return httpx2.Response(304, headers={"ETag": 'W/"abc"'})
        return httpx2.Response(200, headers={"ETag": 'W/"abc"'}, json=[])
    if path == "/repos/leynos/limited":
        return httpx2.Response(429, headers={"Retry-After": "45"})
    if path == "/repos/leynos/broken":
        return httpx2.Response(502)
    return httpx2.Response(404)


@pytest.mark.asyncio
async def test_rest_supports_etag_not_modified_and_maps_rate_limit_and_5xx() -> None:
    """Conditional REST returns 304; 429/403 map rate_limited; 502 maps http."""
    transport = GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            _SINGLE_INSTALL, api_handler=_rest_api_handler
        ),
    )
    try:
        not_mod = await transport.get_rest(
            "leynos", "/repos/leynos/ishiban/issues", etag='W/"abc"'
        )
        assert not_mod.status_code == 304, "Conditional match must return HTTP 304."
        assert not_mod.body == b"", "HTTP 304 response must return empty bytes."
        assert not_mod.etag == 'W/"abc"', "ETag header must be preserved."

        with pytest.raises(GitHubRateLimitError) as rl_exc:
            await transport.get_rest("leynos", "/repos/leynos/limited")
        assert rl_exc.value.retry_after_seconds == 45, (
            "Retry-After seconds must propagate on rate-limit errors."
        )

        with pytest.raises(GitHubHTTPError) as http_exc:
            await transport.get_rest("leynos", "/repos/leynos/broken")
        assert http_exc.value.status_code == 502, (
            "HTTP 502 status code must propagate on HTTP errors."
        )
    finally:
        await transport.close()


def _make_partition_transport(
    seen_install_owners: list[tuple[str, set[str]]],
) -> httpx2.MockTransport:
    """Build a MockTransport recording GraphQL owner sets per bearer token.

    Returns
    -------
    httpx2.MockTransport
        Mock transport for multi-installation partition property tests.
    """
    installs = (
        make_installation_payload(101, "leynos"),
        make_installation_payload(202, "df12", account_type="Organization"),
    )
    return make_github_app_mock_transport(
        installs,
        api_handler=make_alias_graphql_handler(seen_install_owners),
    )


@settings(max_examples=20, deadline=None)
@given(
    owners=st.lists(
        st.sampled_from(["leynos", "df12", "uninstalled"]),
        min_size=2,
        max_size=12,
    ),
)
def test_read_pr_batch_partitions_strictly_by_installation_property(
    owners: list[str],
) -> None:
    """Every GraphQL request contains repositories from exactly one installation."""
    urls = [
        f"https://github.com/{owner}/repo-{i}/pull/{i + 1}"
        for i, owner in enumerate(owners)
    ]
    owner_to_install = {"leynos": 101, "df12": 202}
    seen_install_owners: list[tuple[str, set[str]]] = []
    expected_aliases = {
        f"p{i}" for i, owner in enumerate(owners) if owner in owner_to_install
    }

    async def _run() -> None:
        """Execute one generated multi-owner PR batch and assert isolation."""
        transport = GitHubAppTransport(
            GitHubAppConfig(app_id=6169224),
            TEST_RSA_KEY,
            http_transport=_make_partition_transport(seen_install_owners),
        )
        try:
            if not expected_aliases:
                with pytest.raises(GitHubNotInstalledError):
                    await transport.read_pr_batch(urls)
                assert not seen_install_owners, (
                    "All-uninstalled batches must send zero GraphQL HTTP requests."
                )
                return
            result, code = await transport.read_pr_batch(urls)
        finally:
            await transport.close()
        for auth, req_owners in seen_install_owners:
            assert len(req_owners) == 1, (
                "Each GraphQL request must target one installation owner only."
            )
            only_owner = next(iter(req_owners))
            assert auth == f"Bearer ghs_mock_{owner_to_install[only_owner]}", (
                "GraphQL request must authorize with the matching installation token."
            )
        assert set((result.data or {}).keys()) == expected_aliases, (
            "All accessible aliases must be preserved across splits."
        )
        assert (code != 0) == any(owner not in owner_to_install for owner in owners), (
            "Uninstalled owners must mark batch partial without dropping siblings."
        )

    asyncio.run(_run())
