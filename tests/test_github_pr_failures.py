"""Fixed failure categories from the bounded GitHub lookup adapter."""

import asyncio
import typing as typ
from unittest import mock

import msgspec
import pytest
from test_github_pr_support import (
    make_alias_graphql_handler,
    make_mock_app_reader,
    write_test_github_app_config,
)
from test_pull_requests import PR_URL

from ishiban import github_transport
from ishiban.collector import Collector
from ishiban.github_app_config import (
    GitHubAppAuthError,
    GitHubHTTPError,
    GitHubNotInstalledError,
    GitHubRateLimitError,
)
from ishiban.github_pr import read_pull_requests
from ishiban.protocol import ProtocolError
from ishiban.pull_request_details import PullRequestTitles

if typ.TYPE_CHECKING:
    import pathlib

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


@pytest.mark.asyncio
async def test_lookups_without_a_client_never_read_ambient_settings(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Valid settings in the environment must not reach an unconfigured reader."""
    write_test_github_app_config(tmp_path / "ishiban")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    load = mock.Mock(wraps=github_transport.load_github_app_config)
    monkeypatch.setattr(github_transport, "load_github_app_config", load)
    collector = Collector.primary(mock.Mock(), "workspace")
    lookup = await collector._lookup_pull_requests([PR_URL])
    refresh = await PullRequestTitles().refresh([PR_URL])
    assert (lookup.failure, refresh.failure) == ("auth", "auth"), (
        "A missing client must be reported, not replaced."
    )
    client = make_mock_app_reader(make_alias_graphql_handler([]))
    supplied = await read_pull_requests([PR_URL], transport=client)
    assert set(supplied.records) == {PR_URL}, "A supplied client must be used."
    load.assert_not_called()
