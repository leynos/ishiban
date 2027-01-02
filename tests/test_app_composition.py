"""Application composition carries configuration into cookies, readers and serve."""

import asyncio
import dataclasses as dc
import json
import os
import typing as typ
from unittest import mock

import pytest
from enrichment_boundary_support import seed_pull_request_session
from falcon import testing
from test_github_pr_support import (
    make_alias_graphql_handler,
    make_mock_app_client,
    write_test_github_app_config,
)

from ishiban import cli
from ishiban.api import create_app
from ishiban.api_routes import AppConfig, default_cookie_secret
from ishiban.github_app_config import GitHubAppAuthError
from ishiban.interface_state import COOKIE_NAME, load_signing_key
from tests.storage_support import opened_store
from tests.test_interface_state import DEFAULT_STATE, parse_cookie

if typ.TYPE_CHECKING:
    import pathlib

    from falcon import asgi

    from ishiban.github_app_transport import GitHubAppTransport

SECRET = b"c" * 32
SAVED = {"density": "roomy", "presentation": "matrix"}


async def _save(app: asgi.App) -> str:
    """Save one preference and return the signed cookie value.

    Returns
    -------
    str
        Token issued by ``app``.
    """
    async with testing.ASGIConductor(app) as conductor:
        saved = await conductor.simulate_post(
            "/api/v1/interface-state",
            body=json.dumps(SAVED),
            headers={"content-type": "application/json"},
        )
    return parse_cookie(saved.headers["set-cookie"]).value


async def _restore(app: asgi.App, token: str) -> object:
    """Read the preferences ``app`` accepts from ``token``.

    Returns
    -------
    object
        Interface state published in the snapshot.
    """
    async with testing.ASGIConductor(app) as conductor:
        snapshot = await conductor.simulate_get(
            "/api/v1/snapshot", headers={"cookie": f"{COOKIE_NAME}={token}"}
        )
    return snapshot.json["interfaceState"]


@pytest.mark.asyncio
async def test_each_secret_route_signs_the_same_cookies(
    tmp_path: pathlib.Path,
) -> None:
    """A cookie survives a restart through either way of supplying its secret."""
    async with opened_store(tmp_path) as store:
        token = await _save(create_app(store, AppConfig(cookie_secret=SECRET)))
        fallback = create_app(store, AppConfig(), cookie_secret=SECRET)
        assert await _restore(fallback, token) == SAVED, (
            "The argument must fill a secret that AppConfig omits."
        )
        configured = create_app(
            store, AppConfig(cookie_secret=SECRET), cookie_secret=b"x" * 32
        )
        assert await _restore(configured, token) == SAVED, (
            "A configured secret must win over the argument."
        )
        other = create_app(store, AppConfig(cookie_secret=b"x" * 32))
        assert await _restore(other, token) == DEFAULT_STATE, (
            "A different secret must reject the cookie."
        )


def test_default_cookie_secret_keeps_or_generates_a_key() -> None:
    """Only an absent or empty secret is replaced, with fresh random bytes."""
    assert default_cookie_secret(AppConfig(cookie_secret=SECRET)) == SECRET, (
        "A configured secret must be returned unchanged."
    )
    for missing in (None, b""):
        config = AppConfig(cookie_secret=missing)
        first, second = default_cookie_secret(config), default_cookie_secret(config)
        assert len(first) == 32, "Generate a full-length signing key."
        assert first != second, "Generated keys must not be predictable."


async def _pull_requests(
    app: asgi.App, method: str, session_id: str, revision: int
) -> dict[str, object]:
    """Read (``GET``) or look up (``POST``) one session's pull requests.

    Returns
    -------
    dict[str, object]
        The route's decoded reply.
    """
    async with testing.ASGIConductor(app) as conductor:
        reply = await conductor.simulate_request(
            method,
            "/api/v1/session-pull-requests",
            params={
                "sessionId": session_id,
                "workspaceId": "w1",
                "lastEventId": str(revision),
            },
        )
    assert reply.status_code == 200, "A lookup must not fail the inspector route."
    return reply.json


@pytest.mark.asyncio
async def test_inspector_uses_and_closes_the_supplied_client(
    tmp_path: pathlib.Path,
) -> None:
    """Only a refresh builds the client, and shutdown closes it once."""
    client = make_mock_app_client(("example",), make_alias_graphql_handler([]))
    close = mock.AsyncMock(wraps=client.close)
    spy = mock.Mock(read_pr_batch=client.read_pr_batch, close=close)
    build = mock.Mock(return_value=spy)
    async with opened_store(tmp_path) as store:
        revision = await seed_pull_request_session(store, "with-pr")
        app = create_app(store, AppConfig(github_transport=build))
        await _pull_requests(app, "GET", "with-pr", revision)
        build.assert_not_called()
        close.assert_not_awaited()
    async with opened_store(tmp_path) as store:
        app = create_app(store, AppConfig(github_transport=build))
        await _pull_requests(app, "POST", "with-pr", revision)
    build.assert_called_once_with()
    close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_app_starts_and_answers_without_github_settings(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A client that cannot be built costs only the titles."""
    build = mock.Mock(side_effect=GitHubAppAuthError("not configured"))
    async with opened_store(tmp_path) as store:
        revision = await seed_pull_request_session(store, "with-pr")
        app = create_app(store, AppConfig(github_transport=build))
        reply = await _pull_requests(app, "POST", "with-pr", revision)
    build.assert_called_once_with()
    assert reply["refresh"] == {
        "isPartial": True,
        "failure": "auth",
        "defaults": "ok",
    }, "The reply must say why titles are missing."
    assert "PR titles unavailable category=auth" in caplog.text, "Report the cause."


class _Serve(typ.NamedTuple):
    """Run ``serve`` against prepared directories without opening a socket."""

    state: pathlib.Path
    assets: pathlib.Path
    compose: mock.Mock
    listener: mock.Mock

    def run(
        self,
        config_directory: pathlib.Path | None,
        cache_directory: pathlib.Path | None,
    ) -> AppConfig:
        """Start the command and return the configuration it gave the app.

        Returns
        -------
        AppConfig
            Second argument of the command's only ``create_app`` call.
        """
        cli.serve(
            directories=cli.CommandDirectories(
                state_directory=self.state,
                config_directory=config_directory,
                cache_directory=cache_directory,
            ),
            web_root=self.assets,
        )
        self.listener.assert_called_once()
        return self.compose.call_args.args[1]


def _build(config: AppConfig) -> GitHubAppTransport:
    """Build the client as the first GitHub lookup does.

    Returns
    -------
    GitHubAppTransport
        Client that the test must close.
    """
    assert config.github_transport is not None, "``serve`` must supply a factory."
    return config.github_transport()


@pytest.fixture
def serving(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> _Serve:
    """Prepare a saved workspace and browser assets, and replace the listener.

    Returns
    -------
    _Serve
        Runner whose app is composed for real.
    """
    state = tmp_path / "state"
    state.mkdir()
    (state / "workspace.json").write_text(
        '{"workspaceId":"w1","selector":"leynos"}', encoding="utf-8"
    )
    assets = tmp_path / "web"
    assets.mkdir()
    (assets / "index.html").write_text("<title>Ishiban</title>", encoding="utf-8")
    serve = _Serve(state, assets, mock.Mock(wraps=create_app), mock.Mock())
    monkeypatch.setattr(cli, "create_app", serve.compose)
    monkeypatch.setattr(cli.board_server, "run", serve.listener)
    return serve


@pytest.mark.parametrize("is_explicit", [True, False], ids=["option", "xdg-default"])
def test_serve_composes_the_selected_directories(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    serving: _Serve,
    *,
    is_explicit: bool,
) -> None:
    """``serve`` hands its directories, selector and signing key to the app."""
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    expected = tmp_path / "chosen" if is_explicit else xdg / "ishiban"
    cache = tmp_path / ("cache" if is_explicit else "xdg-cache/ishiban")
    write_test_github_app_config(expected)
    config = serving.run(
        expected if is_explicit else None, cache if is_explicit else None
    )
    assert dc.replace(config, github_transport=None) == AppConfig(
        assets=serving.assets,
        workspace_slug="leynos",
        cookie_secret=load_signing_key(serving.state),
        config_directory=expected if is_explicit else None,
        cache_directory=cache,
    ), "The app must receive the assets, selector, key and cache the command resolved."
    asyncio.run(_build(config).close())
    (expected / "config.toml").unlink()
    with pytest.raises(GitHubAppAuthError, match="not configured"):
        _build(config)


def test_serve_starts_without_a_usable_configuration_directory(
    serving: _Serve,
) -> None:
    """Only a GitHub lookup needs the directory, so only a lookup reports it."""
    unusable = {"XDG_CONFIG_HOME": "", "HOME": "relative"}
    with mock.patch.dict(os.environ, unusable):
        config = serving.run(None, serving.state / "cache")
        with pytest.raises(GitHubAppAuthError, match="could not be resolved"):
            _build(config)
