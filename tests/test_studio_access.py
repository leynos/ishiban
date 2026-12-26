"""Check that Studio caches private issues only while access is proven."""

import contextlib
import logging
import typing as typ
from unittest import mock

import httpx2
import pytest
from diagnostic_assertions import is_allowed_warning
from studio_support import app_transport, linked_reader, studio_transport
from test_github_pr_support import make_installation_payload

from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_issue_reads import list_cached_issues
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink
from ishiban.studio_lody_sync import record_sync_failure
from ishiban.studio_service import StudioService, StudioServiceConfig

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_http import GitHubGraphQLResponse
    from ishiban.github_app_transport import GitHubAppTransport

_WS = "ws-1"
_REPO = "leynos/ishiban"
_NOW = "2026-12-11T21:00:00Z"
_LIST = "github_issues_list"
_DETAIL = ("github_issue_comments", f"{_REPO}#104")


@contextlib.asynccontextmanager
async def _private_cache(
    tmp_path: pathlib.Path,
) -> cabc.AsyncIterator[RemoteCacheStore]:
    """Link one private repository whose access is not yet known.

    Yields
    ------
    RemoteCacheStore
        Open cache without any issues.
    """
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        link = CachedWorkspaceRepoLink(_REPO, 1, is_private=True)
        await replace_workspace_repositories(cache, _WS, [link], _NOW)
        yield cache
    finally:
        await cache.close()


def _revoke_during(
    transport: GitHubAppTransport, cache: RemoteCacheStore
) -> mock.AsyncMock:
    """Remove the installation after GitHub answers but before the cache writes.

    Returns
    -------
    unittest.mock.AsyncMock
        Replacement for the client's GraphQL call.
    """
    fetch = transport.execute_graphql

    async def _fetch(
        owner: str, query: str, *, variables: dict[str, object]
    ) -> GitHubGraphQLResponse:
        """Answer the query, then reconcile the lost access.

        Returns
        -------
        GitHubGraphQLResponse
            The answer that GitHub gave while access still held.
        """
        answer = await fetch(owner, query, variables=variables)
        gone = studio_transport(installed=False)
        try:
            await StudioGitHubSync(cache, gone).sync_installations(_WS)
        finally:
            await gone.close()
        return answer

    return mock.AsyncMock(side_effect=_fetch)


@pytest.mark.asyncio
@pytest.mark.parametrize("is_revoked", [False, True], ids=["unknown", "revoked"])
async def test_detail_without_proven_access_stores_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, *, is_revoked: bool
) -> None:
    """Keep out a private issue that access no longer covers, or never did."""
    transport = studio_transport()
    try:
        async with _private_cache(tmp_path) as cache:
            sync = StudioGitHubSync(cache, transport)
            if is_revoked:
                await sync.sync_installations(_WS)
                patched = _revoke_during(transport, cache)
                monkeypatch.setattr(transport, "execute_graphql", patched)
            outcome = await sync.sync_issue_detail(_REPO, 104)
            assert (outcome.freshness, outcome.error_category) == (
                "stale",
                "not_installed",
            ), "Report the refusal, not a refresh."
            mark = await cache.read_watermark(*_DETAIL)
            assert mark is not None, "Record the refusal so reads back off."
            assert mark.last_status == "error", "Never record a success."
            async with cache.engine.connect() as conn:
                for query in (
                    "SELECT count(*) FROM github_issues",
                    "SELECT count(*) FROM github_issue_comments",
                ):
                    rows = await conn.exec_driver_sql(query)
                    assert rows.scalar() == 0, "Keep private text out of the cache."
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_proven_access_clears_refusals_but_not_rate_limits(
    tmp_path: pathlib.Path,
) -> None:
    """A repaired installation answers only the failures that it caused."""
    transport = studio_transport()
    try:
        async with _private_cache(tmp_path) as cache:
            await record_sync_failure(cache, _LIST, _REPO, ("not_installed", None))
            await record_sync_failure(cache, *_DETAIL, ("rate_limited", 60))
            await StudioGitHubSync(cache, transport).sync_installations(_WS)
            assert await cache.read_watermark(_LIST, _REPO) is None, "Try again now."
            waiting = await cache.read_watermark(*_DETAIL)
            assert waiting is not None, "Keep waiting for the provider's reset."
    finally:
        await transport.close()


def _service(
    tmp_path: pathlib.Path, transport: GitHubAppTransport, *names: str
) -> StudioService:
    """Create a service whose workspace links private repositories.

    Returns
    -------
    StudioService
        Service that the test must close.
    """
    return StudioService(
        StudioServiceConfig(
            workspace_id=_WS,
            workspace_slug="leynos",
            cache_directory=tmp_path / "cache",
            transport_factory=lambda: transport,
            lody_reader=linked_reader(*names, is_private=True),
        )
    )


@pytest.mark.asyncio
async def test_a_repository_linked_later_is_checked_before_its_first_read(
    tmp_path: pathlib.Path,
) -> None:
    """A current installation check does not cover a repository linked since."""
    early = _service(tmp_path, studio_transport(), "leynos/other")
    try:
        await early.get_repositories()
    finally:
        await early.close()
    service = _service(tmp_path, studio_transport(), "leynos/other", _REPO)
    try:
        await service.initialize()
        links = [
            CachedWorkspaceRepoLink(name, number, is_private=True)
            for number, name in enumerate(("leynos/other", _REPO), start=1)
        ]
        await replace_workspace_repositories(service.cache, _WS, links, _NOW)
        reply = await service.get_issues(repository=_REPO)
        assert reply.payload["errorCategory"] is None, "Prove access first."
        assert reply.payload["issues"], "Then read the private issues."
        assert await list_cached_issues(service.cache, repository=_REPO), "Cache them."
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "delay"),
    [
        (httpx2.Response(500), 30),
        (httpx2.Response(429, headers={"Retry-After": "120"}), 120),
    ],
    ids=["failure", "rate-limit"],
)
async def test_partial_inventory_backs_off_and_says_so(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    answer: httpx2.Response,
    delay: int,
) -> None:
    """An unreadable selection waits before Studio repeats its many pages."""
    calls: list[str] = []

    def _api(request: httpx2.Request) -> httpx2.Response:
        """Count each request and give the scripted failure.

        Returns
        -------
        httpx2.Response
            The same failure every time.
        """
        calls.append(request.url.path)
        return answer

    selected = make_installation_payload(101, "leynos") | {
        "repository_selection": "selected"
    }
    service = _service(tmp_path, app_transport([selected], _api), _REPO)
    try:
        with caplog.at_level(logging.WARNING, "ishiban.studio_service"):
            replies = [await service.get_repositories() for _ in range(2)]
        mark = await service.cache.read_watermark("github_app_installations", _WS)
        assert mark is not None, "Record the partial read."
        assert mark.last_status == "partial", "Name the outcome."
        assert mark.retry_after_at is not None, "Say when to read again."
        assert mark.retry_after_at > mark.expires_at, "Wait after the failure."
        assert service.cache.clock.after_iso(delay) >= mark.retry_after_at, "No later."
        assert service.cache.clock.after_iso(delay - 25) < mark.retry_after_at, (
            "Honour the provider's delay."
        )
        assert [reply.payload["errorCategory"] for reply in replies] == [
            "partial",
            "partial",
        ], "Keep reporting the partial read while waiting."
        assert len(calls) == 1, "Do not repeat the inventory while waiting."
    finally:
        await service.close()
    warnings = [r for r in caplog.records if r.name == "ishiban.studio_service"]
    assert warnings, "Log the partial inventory."
    assert all(is_allowed_warning(r.name, r.getMessage()) for r in warnings), (
        "Log only allowlisted messages."
    )
