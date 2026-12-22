"""Shared mocked GitHub App HTTPS fixtures for pull-request and transport tests."""

import datetime as dt
import json
import re
import typing as typ

import httpx2
from joserfc.jwk import RSAKey

from ishiban import github_transport
from ishiban.github_app_config import GitHubAppConfig
from ishiban.github_app_transport import GitHubAppTransport, TransportClocks

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    import pytest

TEST_RSA_KEY = RSAKey.generate_key(2048)
_ALIAS_RE = re.compile(r'(p[0-9]+):repository\(owner:"([^"]+)",name:"([^"]+)"\)')
_OWNER_RE = re.compile(r'owner:"([^"]+)"')


def write_test_github_app_config(
    config_directory: pathlib.Path, *, app_id: int = 6169224
) -> pathlib.Path:
    """Write a valid ``config.toml`` and ``0o600`` test RSA PEM file.

    Returns
    -------
    pathlib.Path
        The populated configuration directory path.
    """
    config_directory.mkdir(parents=True, exist_ok=True)
    (config_directory / "config.toml").write_text(
        f"[github_app]\napp_id = {app_id}\n", encoding="utf-8"
    )
    pem_path = config_directory / "github-app.pem"
    pem_path.write_bytes(TEST_RSA_KEY.as_pem(private=True))
    pem_path.chmod(0o600)
    return config_directory


def future_expires_iso(
    *, base_epoch: float | None = None, offset_seconds: int = 3600
) -> str:
    """Return an ISO-8601 UTC expiry timestamp ``offset_seconds`` in the future.

    Returns
    -------
    str
        UTC timestamp string formatted as ``YYYY-MM-DDTHH:MM:SSZ``.
    """
    base = (
        dt.datetime.now(tz=dt.UTC)
        if base_epoch is None
        else dt.datetime.fromtimestamp(base_epoch, tz=dt.UTC)
    )
    future = base + dt.timedelta(seconds=offset_seconds)
    return future.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_installation_payload(
    install_id: int,
    login: str,
    *,
    account_type: str = "User",
    suspended_at: str | None = None,
) -> dict[str, object]:
    """Build one ``GET /app/installations`` wire JSON object.

    Returns
    -------
    dict[str, object]
        Wire-format installation descriptor.
    """
    return {
        "id": install_id,
        "account": {"login": login, "type": account_type},
        "repository_selection": "all",
        "suspended_at": suspended_at,
    }


def make_github_app_mock_transport(
    installations: cabc.Sequence[dict[str, object]],
    *,
    token_factory: cabc.Callable[[str], str] | None = None,
    api_handler: cabc.Callable[[httpx2.Request], httpx2.Response] | None = None,
) -> httpx2.MockTransport:
    """Build one reusable ``httpx2.MockTransport`` serving GitHub App endpoints.

    Returns
    -------
    httpx2.MockTransport
        Mock transport handling installations, token minting, and API routes.
    """
    install_list = list(installations)
    mint = (
        (lambda install_id: f"ghs_mock_{install_id}")
        if token_factory is None
        else token_factory
    )

    def handler(request: httpx2.Request) -> httpx2.Response:
        """Route GitHub App auth and API paths to scripted handlers.

        Returns
        -------
        httpx2.Response
            Scripted HTTP response for ``request``.
        """
        path = request.url.path
        if path == "/app/installations":
            return httpx2.Response(200, json=install_list)
        if path.endswith("/access_tokens"):
            install_id = path.split("/")[3]
            return httpx2.Response(
                201,
                json={"token": mint(install_id), "expires_at": future_expires_iso()},
            )
        if api_handler is not None:
            return api_handler(request)
        return httpx2.Response(404)

    return httpx2.MockTransport(handler)


def make_mock_app_client(
    owners: cabc.Sequence[str],
    api_handler: cabc.Callable[[httpx2.Request], httpx2.Response],
    *,
    clocks: TransportClocks | None = None,
) -> GitHubAppTransport:
    """Build an App client with one mocked installation for each owner.

    Returns
    -------
    GitHubAppTransport
        In-process client; the caller owns closing it.
    """
    installations = [
        make_installation_payload(101 + index, owner)
        for index, owner in enumerate(owners)
    ]
    return GitHubAppTransport(
        GitHubAppConfig(app_id=6169224),
        TEST_RSA_KEY,
        http_transport=make_github_app_mock_transport(
            installations, api_handler=api_handler
        ),
        clocks=clocks,
    )


def install_mock_github_app(
    monkeypatch: pytest.MonkeyPatch,
    graphql_handler: cabc.Callable[[httpx2.Request], httpx2.Response],
    *,
    owners: cabc.Sequence[str] = ("example", "leynos"),
) -> None:
    """Patch ``build_github_app_transport`` with an in-process ``httpx2`` mock."""
    installations = [
        make_installation_payload(100 + index, owner)
        for index, owner in enumerate(owners)
    ]

    def api_handler(request: httpx2.Request) -> httpx2.Response:
        """Delegate ``/graphql`` calls to ``graphql_handler``.

        Returns
        -------
        httpx2.Response
            GraphQL response or HTTP 404 for unknown paths.
        """
        if request.url.path == "/graphql":
            return graphql_handler(request)
        return httpx2.Response(404)

    mock_transport = make_github_app_mock_transport(
        installations, api_handler=api_handler
    )

    def _factory(
        config_directory: pathlib.Path | None = None,
        *,
        environ: cabc.Mapping[str, str] | None = None,
        http_transport: httpx2.AsyncBaseTransport | None = None,
    ) -> GitHubAppTransport:
        """Return a mocked GitHubAppTransport using ``mock_transport``.

        Returns
        -------
        GitHubAppTransport
            In-process mocked GitHub App transport.
        """
        _ = config_directory, environ, http_transport
        return GitHubAppTransport(
            GitHubAppConfig(app_id=6169224),
            TEST_RSA_KEY,
            http_transport=mock_transport,
        )

    monkeypatch.setattr(github_transport, "build_github_app_transport", _factory)


def install_scripted_queries(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    responses: list[dict[str, typ.Any]],
) -> pathlib.Path:
    """Install a mocked GitHub App transport replaying scripted GraphQL JSON.

    Returns
    -------
    pathlib.Path
        Query log file written as one GraphQL query per line.
    """
    log_path = tmp_path / "queries.jsonl"
    call_index = 0

    def graphql_handler(request: httpx2.Request) -> httpx2.Response:
        """Record each incoming GraphQL query and replay the next scripted payload.

        Returns
        -------
        httpx2.Response
            HTTP 200 JSON response from ``responses``.
        """
        nonlocal call_index
        query = json.loads(request.content)["query"]
        existing = (
            log_path.read_text(encoding="utf-8").splitlines()
            if log_path.exists()
            else []
        )
        existing.append(query)
        log_path.write_text("\n".join(existing) + "\n", encoding="utf-8")
        payload = responses[call_index]
        call_index += 1
        return httpx2.Response(200, json=payload)

    install_mock_github_app(monkeypatch, graphql_handler)
    return log_path


def make_alias_graphql_handler(
    seen_requests: list[tuple[str, set[str]]],
    *,
    title_prefix: str = "",
) -> cabc.Callable[[httpx2.Request], httpx2.Response]:
    """Build a GraphQL handler recording bearer/owner sets and echoing aliases.

    Returns
    -------
    collections.abc.Callable[[httpx2.Request], httpx2.Response]
        Handler returning PR metadata for every ``p{index}`` alias in the query.
    """

    def api_handler(request: httpx2.Request) -> httpx2.Response:
        """Record bearer token and owner set while returning PR payloads.

        Returns
        -------
        httpx2.Response
            HTTP 200 GraphQL JSON payload matching requested aliases.
        """
        auth = request.headers["authorization"]
        query = json.loads(request.content)["query"]
        seen_requests.append((auth, {m.lower() for m in _OWNER_RE.findall(query)}))
        data = {
            alias: {
                "defaultBranchRef": {"name": "main"},
                "pullRequest": {
                    "title": f"{title_prefix}{owner}/{repo}",
                    "state": "OPEN",
                    "isDraft": False,
                },
            }
            for alias, owner, repo in _ALIAS_RE.findall(query)
        }
        return httpx2.Response(200, json={"data": data})

    return api_handler


def assert_default_branch_query_cache(queries: list[str]) -> None:
    """Assert a fresh repository queries its default once and then reuses it."""
    assert queries[0].count("defaultBranchRef{name}") == 1, (
        "Multiple PRs in the same repository must query defaultBranchRef once."
    )
    assert "defaultBranchRef" not in queries[1], (
        "Cached repositories must omit defaultBranchRef from subsequent queries."
    )
