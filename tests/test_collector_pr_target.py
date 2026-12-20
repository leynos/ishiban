"""Verify collector reconciliation of primary-PR target facts."""

import asyncio
import logging
import typing as typ

import pytest
from diagnostic_assertions import assert_warning_contract
from storage_support import opened_store
from test_primary_pr_target import (
    PR_CACHED_TERMINAL,
    PR_FIRST_TERMINAL,
    PR_LOWER,
    PR_UPPER,
    _make_pr,
    _make_stack,
)
from test_pull_requests import _collector_with_cached_pr

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_enrichment import EnrichmentCaches
from ishiban.default_branch_cache import DefaultBranchCache, repository_default
from ishiban.domain import PullRequest
from ishiban.github_pr import PullRequestLookupResult
from ishiban.observation import CataloguePage, DiscoveredSession
from ishiban.observation import PullRequestSummary as RawPR

if typ.TYPE_CHECKING:
    from pathlib import Path


def _capture_lookups(
    monkeypatch: pytest.MonkeyPatch, collector: Collector
) -> list[str]:
    """Capture the URLs the collector asks GitHub to enrich.

    Returns
    -------
    list[str]
        URLs requested through the stubbed lookup, in call order.
    """
    requested: list[str] = []

    async def record(urls: list[str]) -> PullRequestLookupResult:
        """Record one lookup and return empty successful facts.

        Returns
        -------
        PullRequestLookupResult
            Empty successful lookup facts.
        """
        await asyncio.sleep(0)
        requested.extend(urls)
        return PullRequestLookupResult(records={}, is_partial=False)

    monkeypatch.setattr(collector, "_lookup_pull_requests", record)
    return requested


def _install_expiring_cache(
    collector: Collector, now: list[float], branch: str
) -> None:
    """Replace the collector cache with an explicitly advancing clock."""
    cache = DefaultBranchCache(
        clock=lambda: now[0], wall_clock=lambda: now[0], ttl_seconds=60.0
    )
    cache.remember("example/project", branch)
    collector.default_branch_cache = cache


@pytest.mark.asyncio
async def test_collector_reconcile_persists_primary_pr_target_and_terminal_facts() -> (
    None
):
    """Collector persists primary PR target facts across terminal exits."""
    store, collector = _collector_with_cached_pr(
        _make_pr(PR_LOWER),
        _make_pr(PR_UPPER, "draft", base_ref="feat/base"),
    )
    collector.enrichment.pr_stack_cache.update(_make_stack())

    await collector.reconcile(
        CataloguePage(
            ok=True,
            workspace_id="workspace",
            sessions=[
                DiscoveredSession(
                    id="stacked-session",
                    pull_requests=[
                        RawPR(url=PR_LOWER, status="open"),
                        RawPR(url=PR_UPPER, status="draft"),
                    ],
                ),
                DiscoveredSession(
                    id="merged-stacked-session",
                    pull_requests=[RawPR(url=PR_UPPER, status="merged")],
                ),
            ],
        )
    )

    by_id = {entry.session_id: entry for entry in store.entries}
    stacked = by_id["stacked-session"]
    assert stacked.has_non_default_pr_target is True, (
        "Collector must record non-default primary PR targets on the entry."
    )
    assert stacked.primary_pr_base_ref == "feat/base", (
        "Collector must record the primary PR's base branch."
    )
    assert stacked.primary_pr_default_branch == "main", (
        "Collector must record the repository's default branch."
    )

    merged = by_id["merged-stacked-session"]
    assert merged.pull_requests[0].base_ref_name == "feat/base", (
        "Terminal transition must preserve cached base branch metadata."
    )
    assert merged.has_non_default_pr_target is True, (
        "Preserved terminal base branch facts remain consistent with primary target."
    )


@pytest.mark.asyncio
async def test_collector_enriches_first_seen_terminal_pr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A terminal PR without cached facts is queried on first sight."""
    _, collector = _collector_with_cached_pr(_make_pr(PR_CACHED_TERMINAL, "merged"))
    collector.default_branch_cache.remember("example/project", "main")
    requested = _capture_lookups(monkeypatch, collector)
    catalogue = CataloguePage(
        ok=True,
        workspace_id="workspace",
        sessions=[
            DiscoveredSession(
                id="first-seen-terminal",
                pull_requests=[RawPR(url=PR_FIRST_TERMINAL, status="merged")],
            ),
            DiscoveredSession(
                id="cached-terminal",
                pull_requests=[RawPR(url=PR_CACHED_TERMINAL, status="merged")],
            ),
        ],
    )

    await collector._enrich_prs(catalogue)

    assert requested == [PR_FIRST_TERMINAL], (
        "A first-seen terminal PR must be enriched while a cached terminal PR "
        "is not queried again."
    )


@pytest.mark.asyncio
async def test_collector_refreshes_terminal_pr_after_default_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cached terminal PR is refreshed once its repository default expires."""
    _, collector = _collector_with_cached_pr(_make_pr(PR_CACHED_TERMINAL, "merged"))
    now = [0.0]
    _install_expiring_cache(collector, now, "main")
    requested = _capture_lookups(monkeypatch, collector)
    catalogue = CataloguePage(
        ok=True,
        workspace_id="workspace",
        sessions=[
            DiscoveredSession(
                id="cached-terminal",
                pull_requests=[RawPR(url=PR_CACHED_TERMINAL, status="merged")],
            )
        ],
    )

    await collector._enrich_prs(catalogue)
    assert not requested, (
        "A cached terminal PR with a fresh repository default must not be queried."
    )

    now[0] = 61.0
    await collector._enrich_prs(catalogue)
    assert requested == [PR_CACHED_TERMINAL], (
        "The collector must refresh a terminal PR after its default expires."
    )


@pytest.mark.asyncio
async def test_collector_reconcile_applies_a_refreshed_terminal_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An expired terminal default is refreshed and reclassified end to end."""
    store, collector = _collector_with_cached_pr(
        _make_pr(
            PR_LOWER,
            "merged",
            base_ref="release/1.0",
            default_branch="release/1.0",
        )
    )
    now = [0.0]
    _install_expiring_cache(collector, now, "release/1.0")
    refreshed = PullRequest(
        url=PR_LOWER,
        status="merged",
        title="Work",
        base_ref_name="release/1.0",
        default_branch_name="main",
    )
    requested: list[str] = []

    async def lookup(urls: list[str]) -> PullRequestLookupResult:
        """Return refreshed facts with a new repository default.

        Returns
        -------
        PullRequestLookupResult
            The refreshed PR facts and their repository default.
        """
        await asyncio.sleep(0)
        requested.extend(urls)
        return PullRequestLookupResult(
            records={PR_LOWER: refreshed},
            is_partial=False,
            default_branches={"example/project": "main"},
        )

    monkeypatch.setattr(collector, "_lookup_pull_requests", lookup)
    catalogue = CataloguePage(
        ok=True,
        workspace_id="workspace",
        sessions=[
            DiscoveredSession(
                id="terminal-refresh",
                pull_requests=[RawPR(url=PR_LOWER, status="merged")],
            )
        ],
    )

    now[0] = 61.0
    await collector._enrich_prs(catalogue)
    await collector.reconcile(catalogue)

    entry = store.entries[0]
    assert requested == [PR_LOWER], (
        "The expired terminal default must trigger one refreshed lookup."
    )
    assert entry.pull_requests[0].base_ref_name == "release/1.0", (
        "The retained base must survive the refreshed default."
    )
    assert entry.primary_pr_default_branch == "main", (
        "The refreshed repository default must reach the persisted entry."
    )
    assert entry.has_non_default_pr_target is True, (
        "The refreshed default must reclassify the retained base."
    )


def test_repository_default_uses_only_the_primary_pr_repository() -> None:
    """A sibling repository's cached default cannot classify the primary PR."""
    cache = DefaultBranchCache()
    cache.remember("example/sibling", "develop")

    assert repository_default(cache, PR_LOWER) is None, (
        "Only the primary PR's repository may supply its default branch."
    )
    assert repository_default(cache, None) is None, (
        "A missing primary PR has no repository default."
    )


@pytest.mark.asyncio
async def test_mixed_repository_association_uses_the_primary_fallback() -> None:
    """A sibling repository's default must not replace the primary fallback."""
    sibling = "https://github.com/example/sibling/pull/20"
    store, collector = _collector_with_cached_pr()
    collector.default_branch_cache.remember("example/sibling", "develop")
    collector.enrichment.pr_cache[PR_LOWER] = _make_pr(
        PR_LOWER, base_ref="feat/target", default_branch=None
    )
    collector.enrichment.pr_cache[sibling] = _make_pr(
        sibling, "merged", base_ref="main", default_branch="develop"
    )

    await collector.reconcile(
        CataloguePage(
            ok=True,
            workspace_id="workspace",
            sessions=[
                DiscoveredSession(
                    id="mixed-repositories",
                    pull_requests=[
                        RawPR(url=sibling, status="merged"),
                        RawPR(url=PR_LOWER, status="open"),
                    ],
                )
            ],
        )
    )

    entry = store.entries[0]
    assert entry.primary_pr_url == PR_LOWER, (
        "The active PR remains primary over a merged sibling."
    )
    assert entry.primary_pr_default_branch is None, (
        "The sibling repository's default must not supply the primary default."
    )
    assert entry.has_non_default_pr_target is True, (
        "The primary base falls back to main and is non-default."
    )


@pytest.mark.asyncio
async def test_collector_logs_default_branch_fallback_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unknown repository default logs one bounded fallback category."""
    _, collector = _collector_with_cached_pr(_make_pr(PR_LOWER, default_branch=None))

    with caplog.at_level(logging.WARNING, logger="ishiban.collector"):
        await collector.reconcile(
            CataloguePage(
                ok=True,
                workspace_id="workspace",
                sessions=[
                    DiscoveredSession(
                        id="fallback-session",
                        pull_requests=[RawPR(url=PR_LOWER, status="open")],
                    )
                ],
            )
        )

    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.collector",
                "PR target default branch unavailable category=fallback",
            )
        ],
    )


@pytest.mark.asyncio
async def test_retained_base_without_default_logs_fallback(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A default restored with retained facts still reports the fallback."""
    async with opened_store(tmp_path) as store:
        catalogue = CataloguePage(
            ok=True,
            workspace_id=store.workspace_id,
            sessions=[
                DiscoveredSession(
                    id="retained-session",
                    pull_requests=[RawPR(url=PR_LOWER, status="merged")],
                )
            ],
        )
        first = Collector.primary(store, "workspace", CollectorOptions(github=False))
        first.enrichment.pr_cache[PR_LOWER] = _make_pr(
            PR_LOWER, "merged", base_ref="develop", default_branch=None
        )
        first.generation = await store.begin_generation()
        await first.reconcile(catalogue)

        restarted = Collector.primary(
            store, "workspace", CollectorOptions(github=False)
        )
        restarted.generation = first.generation
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="ishiban.collector"):
            await restarted.reconcile(catalogue)

    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.collector",
                "PR target default branch unavailable category=fallback",
            )
        ],
    )


def test_enrichment_caches_drop_facts_outside_the_current_catalogue() -> None:
    """Both enrichment caches are bounded by the current associations."""
    caches = EnrichmentCaches()
    caches.pr_cache[PR_LOWER] = _make_pr(PR_LOWER)
    caches.pr_cache[PR_UPPER] = _make_pr(PR_UPPER)
    caches.pr_stack_cache.update(_make_stack())

    caches.retain([PR_LOWER])

    assert set(caches.pr_cache) == {PR_LOWER}, (
        "Facts for PRs outside the current catalogue must be evicted."
    )
    assert set(caches.pr_stack_cache) == {PR_LOWER}, (
        "Stack facts for PRs outside the current catalogue must be evicted."
    )
