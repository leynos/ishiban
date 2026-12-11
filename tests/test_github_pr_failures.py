"""Fixed failure categories from the bounded GitHub lookup adapter."""

import asyncio
import typing as typ

import msgspec
import pytest
from test_pull_requests import PR_URL

from ishiban.github_app_config import (
    GitHubAppAuthError,
    GitHubHTTPError,
    GitHubNotInstalledError,
    GitHubRateLimitError,
)
from ishiban.github_pr import read_pull_requests
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    from ishiban.github_transport import GitHubResult


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (OSError("cli"), "cli"),
        (TimeoutError("deadline"), "deadline"),
        (ProtocolError("protocol"), "protocol"),
        (msgspec.DecodeError("decode"), "protocol"),
        (GitHubAppAuthError("auth"), "auth"),
        (GitHubNotInstalledError("not_installed"), "not_installed"),
        (GitHubRateLimitError("rate_limited"), "rate_limited"),
        (GitHubHTTPError("http", status_code=502), "http"),
    ],
    ids=[
        "cli",
        "deadline",
        "protocol",
        "decode",
        "auth",
        "not_installed",
        "rate_limited",
        "http",
    ],
)
@pytest.mark.asyncio
async def test_failing_transport_returns_a_typed_category(
    error: Exception, category: str
) -> None:
    """A failing batch reports its fixed category in the lookup result."""

    async def transport(
        urls: list[str], *, known_defaults: dict[str, str] | None = None
    ) -> tuple[GitHubResult, int]:
        """Raise the parametrized transport failure."""
        _ = urls, known_defaults
        await asyncio.sleep(0)
        raise error

    lookup = await read_pull_requests([PR_URL], transport=transport)

    assert lookup.failure == category, (
        "A batch failure must reach callers as its fixed category."
    )
    assert lookup.is_partial is True, "A failed batch stays explicitly partial."
    assert lookup.records == {}, "A failed batch must not fabricate records."
