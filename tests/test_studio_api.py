"""Verify read-only Falcon Studio routes, single-flight coalescing, and errors."""

import asyncio
import typing as typ
from unittest import mock

import pytest
from falcon import testing
from studio_support import stub_lody_catalogues, studio_transport

from ishiban.api import AppConfig, create_app
from ishiban.storage import Store
from ishiban.studio_lody import StudioLodyReader
from ishiban.studio_service import StudioService, StudioServiceConfig

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox

_WS = "ws-1"
_NOW = "2026-12-11T21:15:00Z"


@pytest.mark.asyncio
async def test_studio_routes_serve_cached_data_and_reject_writes(
    tmp_path: pathlib.Path, cmd_mox: CmdMox
) -> None:
    """INV-READONLY-BOUNDARY: All four GET routes work; POST returns 405."""
    stub_lody_catalogues(cmd_mox)
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'observatory.sqlite3'}", _WS)
    await store.initialize()
    service = StudioService(
        StudioServiceConfig(
            workspace_id=_WS,
            workspace_slug="leynos",
            cache_directory=tmp_path / "cache",
            transport_factory=studio_transport,
            lody_reader=StudioLodyReader(),
        )
    )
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
        )
    )
    await service.initialize()
    try:
        from ishiban.storage.remote_cache_lody import replace_workspace_repositories
        from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink

        await replace_workspace_repositories(
            service.cache,
            _WS,
            [CachedWorkspaceRepoLink("leynos/ishiban", 1, is_private=False)],
            _NOW,
        )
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
