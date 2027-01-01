"""Verify read-only Falcon Studio routes, single-flight coalescing, and errors."""

import asyncio
import functools
import pathlib
import typing as typ
from unittest import mock

import httpx2
import msgspec
import pytest
from falcon import asgi, testing
from studio_support import (
    app_transport,
    linked_reader,
    stub_lody_catalogues,
    studio_service,
    studio_transport,
)
from test_github_pr_support import make_installation_payload

from ishiban.api import AppConfig, create_app
from ishiban.storage import Store
from ishiban.studio_api import mount_studio
from ishiban.studio_lody import StudioLodyReader
from ishiban.studio_service import StudioResponse, StudioService, StudioServiceConfig

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from cmd_mox import CmdMox

    from ishiban.github_app_transport import GitHubAppTransport

_WS = "ws-1"


@pytest.mark.asyncio
async def test_studio_routes_serve_cached_data_and_reject_writes(
    tmp_path: pathlib.Path, cmd_mox: CmdMox
) -> None:
    """INV-READONLY-BOUNDARY: All four GET routes work; POST returns 405."""
    stub_lody_catalogues(cmd_mox)
    cmd_mox.stub("mapsplice").returns(stdout='{"format_version":2,"phases":[]}')
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'observatory.sqlite3'}", _WS)
    await store.initialize()
    service = studio_service(tmp_path / "cache", StudioLodyReader())
    app = create_app(
        store,
        AppConfig(
            workspace_slug="leynos",
            cache_directory=tmp_path / "cache",
            studio_service=service,
        ),
    )
    async with testing.ASGIConductor(app) as client:
        repos_resp = await client.get("/api/v1/studio/repositories")
        assert repos_resp.status_code == 200, "Repositories route must succeed."
        assert repos_resp.json["repositories"][0]["accessStatus"] == "accessible", (
            "Linked leynos/ishiban repository must be reconciled as accessible."
        )

        cached = await client.get("/api/v1/studio/repositories")
        assert cached.json["freshness"] == "cached", "Reuse installation TTL."
        assert cached.json["syncedAt"] == repos_resp.json["syncedAt"], (
            "A cache hit must preserve the last successful sync time."
        )
        assert (
            await client.get("/api/v1/studio/issues?repo=other/team")
        ).status_code == 404, "Only linked repositories are readable."
        await _check_roadmap(client)
        await _check_plan(client, service)
        issues_resp = await client.get("/api/v1/studio/issues?repo=leynos/ishiban")
        assert issues_resp.status_code == 200, "Issues route must succeed."
        assert issues_resp.json["issues"][0]["issueNumber"] == 104, (
            "Issues route must return cached open issues."
        )

        detail_resp = await client.get(
            "/api/v1/studio/issue?repo=leynos/ishiban&number=104"
        )
        assert detail_resp.status_code == 200, "Issue detail route must succeed."
        assert detail_resp.json["issue"]["title"] == "Add Studio (4.2.1)", (
            "Issue detail route must return hydrated issue payload."
        )

        assert "Ship Studio step 1." in detail_resp.json["issue"]["promptMarkdown"], (
            "The template must use the cleaned issue and combined plan."
        )
        cat_resp = await client.get("/api/v1/studio/lody-catalogues")
        assert cat_resp.status_code == 200, "Lody catalogues route must succeed."
        assert cat_resp.json["machines"][0]["name"] == "workstation-01", (
            "Lody catalogues route must return cached machines."
        )

        bad_resp = await client.get("/api/v1/studio/issue?repo=invalid&number=0")
        assert bad_resp.status_code == 400, "Invalid repo/number must return 400."

        write_resp = await client.post("/api/v1/studio/issues", json={})
        assert write_resp.status_code == 405, (
            "Mutating POST to read-only Studio routes must be refused with 405."
        )
    await store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("is_configured", [True, False])
async def test_studio_builds_its_client_with_the_supplied_factory(
    tmp_path: pathlib.Path, cmd_mox: CmdMox, *, is_configured: bool
) -> None:
    """The Studio uses the app's factory, never settings it finds itself."""
    stub_lody_catalogues(cmd_mox)
    client = studio_transport()
    close = mock.AsyncMock(wraps=client.close)
    build = mock.Mock(return_value=client)
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'observatory.sqlite3'}", _WS)
    await store.initialize()
    config = AppConfig(
        workspace_slug="leynos",
        cache_directory=tmp_path / "cache",
        github_transport=build if is_configured else None,
    )
    with mock.patch.object(client, "close", close):
        async with testing.ASGIConductor(create_app(store, config)) as conductor:
            build.assert_not_called()
            reply = await conductor.get("/api/v1/studio/repositories")
    assert reply.status_code == 200, "Missing settings must not fail the route."
    assert build.call_count == close.await_count == int(is_configured), (
        "Build one client on the first read and close it at shutdown."
    )
    assert ("auth" in reply.text) is not is_configured, (
        "Only a missing factory may report an authentication failure."
    )


def _not_found(path: list[str]) -> cabc.Callable[[], GitHubAppTransport]:
    """Script the error that GitHub returns when ``path`` does not exist.

    Returns
    -------
    collections.abc.Callable[[], GitHubAppTransport]
        Factory for a client whose every GraphQL read has that error.
    """
    missing = {"repository": None if path == ["repository"] else {"issue": None}}
    body = {"data": missing, "errors": [{"type": "NOT_FOUND", "path": path}]}
    return functools.partial(
        app_transport,
        [make_installation_payload(101, "leynos")],
        lambda _request: httpx2.Response(200, json=body),
    )


class _ColdRead(typ.NamedTuple):
    """Pair one first request with the client that answers it."""

    client: cabc.Callable[[], GitHubAppTransport]
    path: str
    status: int
    category: str | None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        _ColdRead(
            functools.partial(studio_transport, rate_limited=True),
            "issues?repo=leynos/ishiban",
            503,
            "rate_limited",
        ),
        _ColdRead(
            functools.partial(studio_transport, rate_limited=True),
            "issue?repo=leynos/ishiban&number=104",
            503,
            "rate_limited",
        ),
        _ColdRead(
            _not_found(["repository", "issue"]),
            "issue?repo=leynos/ishiban&number=104",
            404,
            None,
        ),
        _ColdRead(
            _not_found(["repository"]),
            "issue?repo=leynos/ishiban&number=104",
            503,
            "protocol",
        ),
    ],
    ids=["list-unread", "issue-unread", "issue-absent", "repository-absent"],
)
async def test_empty_cache_tells_a_failed_read_from_a_missing_issue(
    tmp_path: pathlib.Path, cmd_mox: CmdMox, case: _ColdRead
) -> None:
    """With nothing cached, say whether GitHub failed or the issue is absent."""
    stub_lody_catalogues(cmd_mox)
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'observatory.sqlite3'}", _WS)
    await store.initialize()
    config = AppConfig(
        workspace_slug="leynos",
        cache_directory=tmp_path / "cache",
        github_transport=case.client,
    )
    async with testing.ASGIConductor(create_app(store, config)) as conductor:
        reply = await conductor.get(f"/api/v1/studio/{case.path}")
    observed = (reply.status_code, reply.json["errorCategory"])
    assert observed == (case.status, case.category), (
        "Only a failed read may invite a retry."
    )


@pytest.mark.asyncio
async def test_single_flight_coalesces_concurrent_issue_sync(
    tmp_path: pathlib.Path,
) -> None:
    """L-SINGLE-FLIGHT: Two overlapping refreshes trigger one upstream GraphQL call."""
    calls: list[str] = []
    transport = studio_transport(calls=calls)
    service = StudioService(
        StudioServiceConfig(
            workspace_id=_WS,
            workspace_slug="leynos",
            cache_directory=tmp_path / "cache",
            transport_factory=lambda: transport,
            lody_reader=linked_reader("leynos/ishiban"),
        )
    )
    try:
        first, second = await asyncio.gather(
            service.get_issues(repository="leynos/ishiban", force_refresh=True),
            service.get_issues(repository="leynos/ishiban", force_refresh=True),
        )
        issues = first.payload["issues"]
        assert isinstance(issues, list), "Expected a list."
        assert isinstance(issues[0], dict), "Expected an issue."
        assert issues[0].get("issueNumber") == 104, (
            "First caller must receive refreshed issues."
        )
        assert second.payload["issues"] == issues, (
            "Coalesced caller must receive the same refreshed issues."
        )
        assert calls.count("/graphql") == 1, (
            "Concurrent refreshes for the same scope must coalesce to one GraphQL call."
        )
    finally:
        await service.close()


async def _check_plan(client: testing.ASGIConductor, service: StudioService) -> None:
    """Route an exact plan selector through Falcon and preserve its response."""
    payload: dict[str, object] = {
        "workspaceId": _WS,
        "repository": "leynos/ishiban",
        "number": "1.2.4",
        "plan": {"branch": "main", "commitOid": "b" * 40, "filename": "1.2.4-plan.md"},
    }
    with mock.patch.object(
        service, "get_execplan", return_value=StudioResponse(payload)
    ) as read:
        response = await client.get(
            "/api/v1/studio/roadmap?repo=leynos/ishiban&plan=1.2.4"
        )
    read.assert_awaited_once_with("leynos/ishiban", "1.2.4")
    assert response.status_code == 200, "Serve a linked repository's plan."
    assert response.json == payload, "Keep the exact filename and pinned commit."


async def _check_roadmap(client: testing.ASGIConductor) -> None:
    """Verify repository isolation and the read-only route."""
    roadmap = "/api/v1/studio/roadmap"
    malformed = await client.get(f"{roadmap}?repo=leynos/ishiban&plan=../main")
    assert malformed.status_code == 400, "Accept only dotted numeric task anchors."
    denied = await client.get(f"{roadmap}?repo=other/team&plan=1.2.3")
    assert denied.status_code == 404, "Plan discovery requires a linked repository."
    invalid = await client.get(f"{roadmap}?repo=leynos/ishiban&revision=other")
    assert invalid.status_code == 400, "Arbitrary Git refs must not be accepted."
    foreign = await client.get(f"{roadmap}?repo=other/team&revision=release")
    assert foreign.status_code == 404, "Release reads require a linked repository."
    assert (await client.get(f"{roadmap}?repo=other/team")).status_code == 404, (
        "Reject unlinked roadmap requests."
    )
    for query in ("", "?repo=bad"):
        invalid = await client.get(f"{roadmap}{query}")
        assert invalid.status_code == 400, "Name an owner and a repository."
        assert invalid.headers["cache-control"] == "no-store", "Never cache a refusal."
    document = await client.get(f"{roadmap}?repo=leynos/ishiban")
    assert document.status_code == 200, "Read a linked roadmap."
    assert document.json["export"]["format_version"] == 2, "Use the installed exporter."
    assert document.json["markdown"] == "- [ ] 1.2.3 Ship", "Preserve source."
    repeated = await client.get(f"{roadmap}?repo=leynos/ishiban")
    assert repeated.json["freshness"] == "cached", "Reuse a warm document."
    assert (await client.post(roadmap, json={})).status_code == 405, (
        "Roadmap access is read-only."
    )


def test_positional_cache_directory(tmp_path: pathlib.Path) -> None:
    """Keep prompt configuration out of a positional disposable cache."""
    config = AppConfig(None, None, None, None, tmp_path)
    assert config.cache_directory == tmp_path, "Keep the fifth positional argument."
    assert config.config_directory is None, "Use the default configuration root."


@pytest.mark.asyncio
@pytest.mark.parametrize("is_uneven", [False, True], ids=["table", "uneven"])
async def test_roadmap_route_validates_tables(
    tmp_path: pathlib.Path,
    cmd_mox: CmdMox,
    caplog: pytest.LogCaptureFixture,
    *,
    is_uneven: bool,
) -> None:
    """Keep the Markdown even when a malformed table rules out the export."""
    fixture = pathlib.Path(__file__).parent / "fixtures" / "mapsplice-export-v3.json"
    payload = msgspec.json.decode(fixture.read_bytes())
    if is_uneven:
        payload["phases"][0]["entries"][1]["table"]["rows"][0].pop()
    stub_lody_catalogues(cmd_mox)
    cmd_mox.stub("mapsplice").returns(stdout=msgspec.json.encode(payload).decode())
    service = studio_service(tmp_path / "cache", StudioLodyReader())
    app = asgi.App()
    mount_studio(app, service)
    await service.initialize()
    try:
        async with testing.ASGIConductor(app) as client:
            await client.get("/api/v1/studio/repositories")
            response = await client.get("/api/v1/studio/roadmap?repo=leynos/ishiban")
    finally:
        await service.close()
    assert response.status_code == 200, "Always serve the linked source."
    assert response.json["markdown"] == "- [ ] 1.2.3 Ship", "Keep the fallback."
    assert response.json["export"] == (None if is_uneven else payload), (
        "Only a complete rectangular export may reach the viewer."
    )
    if is_uneven:
        assert "category=table_width" in caplog.text, "Explain the rejected table."
