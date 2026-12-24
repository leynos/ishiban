"""Check how the Studio sync reads GitHub's limits and issue closures."""

import datetime as dt
import typing as typ

import httpx2
import pytest
from studio_support import app_transport
from test_github_pr_support import make_installation_payload

from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_clock import CacheClock
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.studio_lody import SyncOutcome

_REPO = "leynos/ishiban"
_START = dt.datetime(2026, 12, 11, 21, tzinfo=dt.UTC)
_KINDS = {
    "github_issues_list": _REPO,
    "github_issue_comments": f"{_REPO}#104",
}


async def _sync(
    tmp_path: pathlib.Path, kind: str, graphql: httpx2.Response, seen: list[httpx2.URL]
) -> tuple[SyncOutcome, str | None]:
    """Run one public-repository sync against a scripted GraphQL answer.

    Returns
    -------
    tuple[SyncOutcome, str | None]
        The outcome and the time before which Studio must not try again.
    """

    def _api(request: httpx2.Request) -> httpx2.Response:
        """Record the request, then answer GraphQL as scripted.

        Returns
        -------
        httpx2.Response
            The script, or an empty issue page for the REST probe.
        """
        seen.append(request.url)
        return graphql if request.url.path == "/graphql" else httpx2.Response(200)

    transport = app_transport([make_installation_payload(101, "leynos")], _api)
    cache = RemoteCacheStore(tmp_path / "cache", clock=CacheClock(lambda: _START))
    await cache.initialize()
    try:
        link = CachedWorkspaceRepoLink(_REPO, 1, is_private=False)
        await replace_workspace_repositories(
            cache, "ws-1", [link], cache.clock.now_iso()
        )
        sync = StudioGitHubSync(cache, transport)
        outcome = await (
            sync.sync_repository_issues(_REPO)
            if kind == "github_issues_list"
            else sync.sync_issue_detail(_REPO, 104)
        )
        mark = await cache.read_watermark(kind, _KINDS[kind])
        return outcome, mark.retry_after_at if mark else None
    finally:
        await transport.close()
        await cache.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(_KINDS))
@pytest.mark.parametrize(
    ("reset", "delay"),
    [(str(int(_START.timestamp()) + 600), 600), (None, 30), ("soon", 30)],
    ids=["reset", "no-reset", "bad-reset"],
)
async def test_graphql_refusal_waits_for_the_reset(
    tmp_path: pathlib.Path, kind: str, reset: str | None, delay: int
) -> None:
    """GitHub reports a spent GraphQL quota with HTTP 200."""
    headers = {"x-ratelimit-remaining": "0"}
    if reset is not None:
        headers["x-ratelimit-reset"] = reset
    refusal = httpx2.Response(
        200, headers=headers, json={"errors": [{"type": "RATE_LIMITED"}]}
    )
    outcome, retry_at = await _sync(tmp_path, kind, refusal, [])
    assert outcome.error_category == "rate_limited", "Name the limit."
    expected = CacheClock(lambda: _START).after_iso(delay)
    assert retry_at == expected, "Wait until GitHub resets the quota."


@pytest.mark.asyncio
async def test_answer_that_spends_the_last_point_is_kept(
    tmp_path: pathlib.Path,
) -> None:
    """An empty quota limits the next query, not the one that emptied it."""
    answer = httpx2.Response(
        200,
        headers={"x-ratelimit-remaining": "0"},
        json={"data": {"repository": {"issues": {"nodes": []}}}},
    )
    outcome, _ = await _sync(tmp_path, "github_issues_list", answer, [])
    assert (outcome.freshness, outcome.error_category) == ("refreshed", None), (
        "Keep a complete answer."
    )


@pytest.mark.asyncio
async def test_probe_covers_closed_issues(tmp_path: pathlib.Path) -> None:
    """A closure must change the probed page, or GitHub answers 304."""
    seen: list[httpx2.URL] = []
    empty = httpx2.Response(
        200, json={"data": {"repository": {"issues": {"nodes": []}}}}
    )
    await _sync(tmp_path, "github_issues_list", empty, seen)
    (probe,) = [url for url in seen if url.path == f"/repos/{_REPO}/issues"]
    assert probe.params["state"] == "all", "Ask for issues in every state."
