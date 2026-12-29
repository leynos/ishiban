"""Verify RS256 App JWT claims and in-memory installation token lifecycle."""

import asyncio

import httpx2
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from joserfc import jwt
from joserfc.jwk import RSAKey
from test_github_pr_support import (
    TEST_RSA_KEY,
    future_expires_iso,
    make_github_app_mock_transport,
    make_installation_payload,
)

from ishiban.github_app_auth import (
    InstallationTokenManager,
    build_app_jwt,
)
from ishiban.github_app_config import (
    GitHubAppAuthError,
    GitHubAppConfig,
    GitHubAppError,
    GitHubNotInstalledError,
    GitHubRateLimitError,
)

_SHARED_PUB = RSAKey.import_key(TEST_RSA_KEY.as_pem(private=False))


@settings(max_examples=30, deadline=None)
@given(
    app_id=st.integers(min_value=1, max_value=10**9),
    now=st.integers(min_value=1_700_000_000, max_value=2_000_000_000),
)
def test_build_app_jwt_enforces_ten_minute_rs256_window(app_id: int, now: int) -> None:
    """Every generated App JWT verifies with the public key within 600 seconds."""
    token = build_app_jwt(app_id, TEST_RSA_KEY, now=now)
    decoded = jwt.decode(token, _SHARED_PUB, algorithms=["RS256"])
    registry = jwt.JWTClaimsRegistry(
        now=now,
        iss={"essential": True, "value": str(app_id)},
        iat={"essential": True},
        exp={"essential": True},
    )
    registry.validate(decoded.claims)
    assert decoded.header["alg"] == "RS256", "App JWT must sign with RS256."
    assert decoded.claims["iat"] == now - 60, "iat must backdate 60 s for drift."
    assert decoded.claims["exp"] == now + 540, "exp must sit 540 s ahead of now."
    assert decoded.claims["exp"] - decoded.claims["iat"] == 600, (
        "Total JWT lifetime must never exceed GitHub's 10-minute maximum."
    )


def test_build_app_jwt_rejects_public_key() -> None:
    """Passing a public RSAKey fails closed with GitHubAppAuthError."""
    with pytest.raises(GitHubAppAuthError):
        build_app_jwt(6169224, _SHARED_PUB, now=1_700_000_000)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "error_type", "category"),
    [
        (
            404,
            {"message": "Not Found"},
            GitHubNotInstalledError,
            "not_installed",
        ),
        (
            403,
            {"message": "You have exceeded a secondary rate limit."},
            GitHubRateLimitError,
            "rate_limited",
        ),
        (
            403,
            {"message": "Resource not accessible by integration"},
            GitHubAppAuthError,
            "auth",
        ),
    ],
    ids=["missing-installation", "secondary-rate-limit", "permission-denied"],
)
async def test_token_mint_maps_rejected_responses(
    status: int,
    body: dict[str, str],
    error_type: type[GitHubAppError],
    category: str,
) -> None:
    """A rejected token mint keeps its exact GitHub failure category."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        """Reject only the token endpoint for the requested installation.

        Returns
        -------
        httpx2.Response
            The configured non-success response.
        """
        assert request.method == "POST", "Minting must use a POST request."
        assert request.url.path == "/app/installations/42/access_tokens", (
            "The manager must request the target installation token."
        )
        return httpx2.Response(status, json=body)

    async with httpx2.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx2.MockTransport(handler),
    ) as client:
        manager = InstallationTokenManager(
            GitHubAppConfig(app_id=6169224),
            TEST_RSA_KEY,
            client=client,
        )
        with pytest.raises(error_type) as raised:
            await manager.get_token(42)

    assert type(raised.value) is error_type, "Preserve the mapped exception type."
    assert raised.value.category == category, "Preserve the mapped failure category."
    if category == "auth":
        assert not isinstance(raised.value, GitHubRateLimitError), (
            "A permission failure must not be classified as a rate limit."
        )


@pytest.mark.asyncio
async def test_token_manager_coalesces_concurrent_mints_and_refreshes_proactively() -> (
    None
):
    """Concurrent callers share one mint; proactive refresh fires at T-300s."""
    mint_calls = 0
    wall_now = 1_800_000_000

    def handler(request: httpx2.Request) -> httpx2.Response:
        """Serve deterministic installation access tokens with wall-clock expiry.

        Returns
        -------
        httpx2.Response
            Mocked token response or HTTP 404.
        """
        nonlocal mint_calls
        if request.url.path == "/app/installations/42/access_tokens":
            mint_calls += 1
            return httpx2.Response(
                201,
                json={
                    "token": f"ghs_token_{mint_calls}",
                    "expires_at": future_expires_iso(base_epoch=wall_now),
                },
            )
        return httpx2.Response(404)

    async with httpx2.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx2.MockTransport(handler),
    ) as client:
        manager = InstallationTokenManager(
            GitHubAppConfig(app_id=6169224),
            TEST_RSA_KEY,
            client=client,
            clock=lambda: float(wall_now),
        )
        tokens = await asyncio.gather(*(manager.get_token(42) for _ in range(8)))
        assert tokens == ["ghs_token_1"] * 8, "Concurrent misses must coalesce."
        assert mint_calls == 1, "Single-flight lock must allow exactly one mint."

        # Inside fresh window (T + 3299 < T + 3600 - 300) reuses cached token.
        wall_now += 3299
        assert await manager.get_token(42) == "ghs_token_1", (
            "Token before proactive refresh threshold must be reused."
        )
        assert mint_calls == 1, "Fresh cached token must not trigger a re-mint."

        # At T + 3300 (exactly 300 s before expiry) proactively refreshes.
        wall_now += 1
        assert await manager.get_token(42) == "ghs_token_2", (
            "Token at or past T-300s must refresh proactively."
        )
        assert mint_calls == 2, "Proactive refresh must mint exactly once."

        # Forced refresh (for 401 retry) mints once immediately.
        assert await manager.get_token(42, force_refresh=True) == "ghs_token_3", (
            "force_refresh must mint a fresh installation token."
        )
        assert mint_calls == 3, "Forced refresh must mint a third token."


@pytest.mark.asyncio
async def test_installation_discovery_routes_owners_and_rejects_suspended() -> None:
    """Owner lookup resolves case-insensitively and rejects missing/suspended."""
    installs = (
        make_installation_payload(191712288, "Leynos"),
        make_installation_payload(
            200000001,
            "PausedOrg",
            account_type="Organization",
            suspended_at="2026-12-01T00:00:00Z",
        )
        | {"repository_selection": "selected"},
    )

    async with httpx2.AsyncClient(
        base_url="https://api.github.com",
        transport=make_github_app_mock_transport(installs),
    ) as client:
        manager = InstallationTokenManager(
            GitHubAppConfig(app_id=6169224),
            TEST_RSA_KEY,
            client=client,
        )
        installations = await manager.list_installations()
        assert len(installations) == 2, "Both installations must be discovered."
        assert installations[0].account_type == "User", (
            "Decoded installation must retain account_type."
        )
        assert installations[1].repository_selection == "selected", (
            "Decoded installation must retain repository_selection."
        )
        assert await manager.resolve_installation_id("leynos") == 191712288, (
            "Owner lookup must resolve case-insensitively to active ID."
        )
        with pytest.raises(GitHubNotInstalledError):
            await manager.resolve_installation_id("pausedorg")
        with pytest.raises(GitHubNotInstalledError):
            await manager.resolve_installation_id("uninstalled-org")
