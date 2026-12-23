"""Application composition carries configuration into cookies, readers and serve."""

import json
import typing as typ
from unittest import mock

import pytest
from falcon import testing
from test_github_pr_support import (
    make_alias_graphql_handler,
    make_mock_app_client,
    write_test_github_app_config,
)

from ishiban import api, cli, pull_request_details
from ishiban.api import create_app
from ishiban.api_routes import AppConfig, default_cookie_secret
from ishiban.github_app_config import GitHubAppAuthError
from ishiban.interface_state import COOKIE_NAME, load_signing_key
from ishiban.pull_request_details import PullRequestTitles
from tests.storage_support import opened_store
from tests.test_interface_state import DEFAULT_STATE, parse_cookie

if typ.TYPE_CHECKING:
    import pathlib

    from falcon import asgi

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


@pytest.mark.asyncio
async def test_shutdown_closes_the_title_reader_once(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ASGI lifespan releases the reader's GitHub connection pool."""
    close = mock.AsyncMock()
    monkeypatch.setattr(PullRequestTitles, "close", close)
    async with opened_store(tmp_path) as store:
        async with testing.ASGIConductor(create_app(store)):
            close.assert_not_awaited()
        close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_title_reader_reuses_and_closes_one_app_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lookups share one injected client, built only when first needed."""
    transport = make_mock_app_client(("leynos",), make_alias_graphql_handler([]))
    close = mock.AsyncMock(wraps=transport.close)
    monkeypatch.setattr(transport, "close", close)
    build = mock.Mock(return_value=transport)
    reader = PullRequestTitles(transport_factory=build)
    build.assert_not_called()
    for number in (1, 2):
        url = f"https://github.com/leynos/ishiban/pull/{number}"
        await reader.refresh([url])
        assert await reader.read([url]) == {url: "leynos/ishiban"}, (
            "Each lookup must read its title through the App client."
        )
    build.assert_called_once_with()
    close.assert_not_awaited()
    await reader.close()
    await reader.close()
    close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_app_defers_the_configured_transport_to_a_lookup(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app starts without settings and reads its own directory when needed."""
    build = mock.Mock(side_effect=GitHubAppAuthError("not configured"))
    monkeypatch.setattr(pull_request_details, "build_github_app_transport", build)
    compose = mock.Mock(wraps=pull_request_details.app_pull_request_titles)
    monkeypatch.setattr(api, "app_pull_request_titles", compose)
    chosen = tmp_path / "chosen"
    async with opened_store(tmp_path) as store:
        create_app(store, AppConfig(config_directory=chosen))
    compose.assert_called_once_with(chosen)
    reader = pull_request_details.app_pull_request_titles(chosen)
    build.assert_not_called()
    await reader.refresh(["https://github.com/leynos/ishiban/pull/1"])
    build.assert_called_once_with(chosen)


@pytest.mark.parametrize("is_explicit", [True, False], ids=["option", "xdg-default"])
def test_serve_composes_the_selected_directories(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, *, is_explicit: bool
) -> None:
    """``serve`` hands its directories, selector and signing key to the app."""
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    expected = tmp_path / "chosen" if is_explicit else xdg / "ishiban"
    write_test_github_app_config(expected)
    state = tmp_path / "state"
    state.mkdir()
    (state / "workspace.json").write_text(
        '{"workspaceId":"w1","selector":"leynos"}', encoding="utf-8"
    )
    assets = tmp_path / "web"
    assets.mkdir()
    (assets / "index.html").write_text("<title>Ishiban</title>", encoding="utf-8")
    compose = mock.Mock(wraps=create_app)
    listener = mock.Mock()
    monkeypatch.setattr(cli, "create_app", compose)
    monkeypatch.setattr(cli.uvicorn, "run", listener)
    cli.serve(
        state_directory=state,
        config_directory=expected if is_explicit else None,
        web_root=assets,
    )
    listener.assert_called_once()
    assert compose.call_args.args[1] == AppConfig(
        assets=assets,
        workspace_slug="leynos",
        cookie_secret=load_signing_key(state),
        config_directory=expected,
    ), "The app must receive every location the command resolved."
