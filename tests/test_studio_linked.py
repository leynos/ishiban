"""Check what Studio reports when it cannot refresh the linked repositories."""

import typing as typ
from unittest import mock

import pytest
from falcon import testing
from studio_support import linked_reader, stub_lody_catalogues, studio_service

from ishiban.api import AppConfig, create_app
from ishiban.storage import Store
from ishiban.storage.remote_cache import SyncWatermark
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_github_readers import IssueQueryFilters
from ishiban.studio_lody import StudioLodyReader, SyncOutcome

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox
    from falcon.testing import Result

    from ishiban.studio_service import StudioService

_WS = "ws-1"
_NOW = "2026-12-11T21:20:00Z"
_FAILED = SyncOutcome(freshness="stale", error_category="cli")


async def _expire_links(service: StudioService) -> None:
    """Let the next request refresh the repository list."""
    expired = SyncWatermark("github_repositories", _WS, _NOW, _NOW, "ok")
    await service.cache.write_watermark(expired)


async def _read(
    tmp_path: pathlib.Path, path: str, reader: StudioLodyReader, *, is_warm: bool
) -> Result:
    """Request one route while Lody can no longer list repositories.

    Returns
    -------
    falcon.testing.Result
        Response to the request that followed the failure.
    """
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'observatory.sqlite3'}", _WS)
    await store.initialize()
    service = studio_service(tmp_path / "cache", reader)
    config = AppConfig(workspace_slug="leynos", studio_service=service)
    async with testing.ASGIConductor(create_app(store, config)) as client:
        if is_warm:
            await client.get("/api/v1/studio/issues?repo=leynos/ishiban")
            await _expire_links(service)
        failing = mock.AsyncMock(return_value=_FAILED)
        with mock.patch.object(reader, "sync_workspace_repositories", failing):
            return await client.get(f"/api/v1/studio/{path}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    ["issues?repo=leynos/ishiban", "issue?repo=leynos/ishiban&number=104", "issues"],
)
async def test_unreadable_links_do_not_make_a_repository_absent(
    tmp_path: pathlib.Path, cmd_mox: CmdMox, path: str
) -> None:
    """Without the link list, Studio cannot say that a repository is unknown."""
    stub_lody_catalogues(cmd_mox)
    reply = await _read(tmp_path, path, StudioLodyReader(), is_warm=False)
    assert (reply.status_code, reply.json["errorCategory"]) == (503, "cli"), (
        "Report the failed read, not an absent repository."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "&plan=1.2.3"])
async def test_unreadable_links_do_not_make_a_roadmap_absent(
    tmp_path: pathlib.Path, cmd_mox: CmdMox, suffix: str
) -> None:
    """Roadmap and plan reads stay retryable while the links are unreadable."""
    stub_lody_catalogues(cmd_mox)
    path = f"roadmap?repo=leynos/ishiban{suffix}"
    reply = await _read(tmp_path, path, StudioLodyReader(), is_warm=False)
    assert reply.status_code == 503, "Report an outage, not a missing roadmap."


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["issues", "issues?repo=leynos/ishiban"])
async def test_warm_issues_admit_that_their_links_are_stale(
    tmp_path: pathlib.Path, cmd_mox: CmdMox, path: str
) -> None:
    """Cached issues stay readable and carry the failure that aged them."""
    stub_lody_catalogues(cmd_mox)
    reply = await _read(tmp_path, path, StudioLodyReader(), is_warm=True)
    assert reply.status_code == 200, "Keep serving cached issues."
    assert reply.json["issues"], "Keep the cached rows."
    assert (reply.json["freshness"], reply.json["errorCategory"]) == ("stale", "cli"), (
        "Say that the repository list could not be refreshed."
    )


@pytest.mark.asyncio
async def test_absent_issue_still_reports_unreadable_links(
    tmp_path: pathlib.Path, cmd_mox: CmdMox
) -> None:
    """GitHub settles that the issue is absent, but not why Lody failed."""
    stub_lody_catalogues(cmd_mox)
    answered = mock.AsyncMock(
        return_value=SyncOutcome("refreshed", is_confirmed_absent=True)
    )
    with mock.patch.object(StudioGitHubSync, "sync_issue_detail", answered):
        path = "issue?repo=leynos/ishiban&number=999"
        reply = await _read(tmp_path, path, StudioLodyReader(), is_warm=True)
    assert reply.status_code == 404, "Trust GitHub about its own issue."
    assert (reply.json["freshness"], reply.json["errorCategory"]) == ("stale", "cli"), (
        "Carry the failed repository refresh."
    )


@pytest.mark.asyncio
async def test_issues_of_other_workspaces_do_not_hide_a_failed_read(
    tmp_path: pathlib.Path,
) -> None:
    """The cache holds an issue, but none that this workspace may list."""
    reader = linked_reader("leynos/ishiban")
    service = studio_service(tmp_path / "cache", reader)
    try:
        await service.get_issues(repository="leynos/ishiban")
        await replace_workspace_repositories(service.cache, _WS, [], _NOW)
        await _expire_links(service)
        failing = mock.AsyncMock(return_value=_FAILED)
        with mock.patch.object(reader, "sync_workspace_repositories", failing):
            reply = await service.get_issues()
    finally:
        await service.close()
    assert reply.result == "unavailable", "Do not report another workspace's issues."
    assert reply.payload["errorCategory"] == "cli", "Name the failed read."


@pytest.mark.asyncio
async def test_a_search_without_matches_is_still_an_answer(
    tmp_path: pathlib.Path,
) -> None:
    """Filters decide what to show, not whether the read worked."""
    service = studio_service(tmp_path / "cache", linked_reader("leynos/ishiban"))
    filters = IssueQueryFilters(query="no such issue")
    try:
        await service.get_issues(repository="leynos/ishiban")
        failing = mock.AsyncMock(return_value=_FAILED)
        with mock.patch.object(service, "_refresh_github", failing):
            reply = await service.get_issues(
                repository="leynos/ishiban", filters=filters
            )
    finally:
        await service.close()
    assert (reply.result, reply.payload["issues"]) == ("found", []), (
        "An empty search over cached issues is a result."
    )
