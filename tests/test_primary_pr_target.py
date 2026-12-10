"""Verify primary-PR target classification and collector reconciliation."""

import asyncio
import logging
import typing as typ

import pytest
from diagnostic_assertions import assert_warning_contract
from test_pull_requests import _collector_with_cached_pr

from ishiban.collector_defaults import repository_default
from ishiban.default_branch_cache import DefaultBranchCache
from ishiban.domain import PullRequest, PullRequestStackFacts
from ishiban.github_pr import _PullRequestLookup
from ishiban.protocol import Catalogue, RawPR, RawSession
from ishiban.workflow import classify_primary_pr_target, select_primary_pr

if typ.TYPE_CHECKING:
    from ishiban.collector import Collector

PR_LOWER = "https://github.com/example/project/pull/10"
PR_UPPER = "https://github.com/example/project/pull/11"
PR_FIRST_TERMINAL = "https://github.com/example/project/pull/12"
PR_CACHED_TERMINAL = "https://github.com/example/project/pull/13"


def _make_pr(
    url: str,
    status: str = "open",
    *,
    base_ref: str | None = "main",
    default_branch: str | None = "main",
) -> PullRequest:
    """Construct a typed pull-request association for target-branch tests.

    Returns
    -------
    PullRequest
        Pull request carrying the supplied lifecycle and branch facts.
    """
    return PullRequest(
        url=url,
        status=status,
        title="Work",
        base_ref_name=base_ref,
        default_branch_name=default_branch,
    )


def _make_stack(
    *,
    lower_cross_repo: bool = False,
) -> dict[str, PullRequestStackFacts]:
    """Build two-PR stack metadata where PR_UPPER targets PR_LOWER's head.

    Returns
    -------
    dict[str, PullRequestStackFacts]
        Stack metadata keyed by ``PR_LOWER`` and ``PR_UPPER``.
    """
    return {
        PR_LOWER: PullRequestStackFacts(
            repository="example/project",
            base_ref_name="main",
            head_ref_name="feat/base",
            is_same_repository=not lower_cross_repo,
            merged_at_epoch=None,
        ),
        PR_UPPER: PullRequestStackFacts(
            repository="example/project",
            base_ref_name="feat/base",
            head_ref_name="feat/dependent",
            is_same_repository=True,
            merged_at_epoch=None,
        ),
    }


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

    async def record(urls: list[str]) -> _PullRequestLookup:
        """Record one lookup and return empty successful facts.

        Returns
        -------
        _PullRequestLookup
            Empty successful lookup facts.
        """
        await asyncio.sleep(0)
        requested.extend(urls)
        return _PullRequestLookup(records={}, is_partial=False)

    monkeypatch.setattr(collector, "_lookup_pull_requests", record)
    return requested


@pytest.mark.parametrize(
    ("base_ref", "default_branch", "expected"),
    [
        (None, None, False),
        ("", "main", False),
        ("   ", "main", False),
        ("main", None, False),
        ("main", "main", False),
        ("feature/stack-base", None, True),
        ("feature/stack-base", "main", True),
        ("master", "master", False),
        ("main", "master", True),
        ("release/1.0", "develop", True),
    ],
)
def test_primary_pr_target_respects_default_branch_and_main_fallback(
    base_ref: str | None,
    default_branch: str | None,
    *,
    expected: bool,
) -> None:
    """Explicit base refs compare against the repository default or main."""
    decision = classify_primary_pr_target([
        _make_pr(PR_LOWER, base_ref=base_ref, default_branch=default_branch)
    ])

    assert decision.targets_non_default_branch is expected, (
        "Primary PR target classification must honour default branch and never "
        "fabricate a non-default target from an absent base ref."
    )


def test_stacked_primary_pr_selects_stack_tip_regardless_of_order() -> None:
    """A dependent PR targeting a prerequisite branch determines the tile cue."""
    lower = _make_pr(PR_LOWER)
    upper = _make_pr(PR_UPPER, "draft", base_ref="feat/base")
    stack = _make_stack()

    for ordering in ([lower, upper], [upper, lower]):
        selected = select_primary_pr(ordering, stack)
        decision = classify_primary_pr_target(ordering, stack)
        assert selected == upper, "The dependent stack tip must be the primary PR."
        assert decision.targets_non_default_branch is True, (
            "A stack tip targeting a prerequisite branch is a non-default target."
        )
        assert decision.base_ref_name == "feat/base", (
            "The recorded base ref must come from the selected stack tip."
        )


def test_active_pr_targeting_default_wins_over_merged_prerequisite() -> None:
    """A merged prerequisite targeting a feature branch does not flag an active PR."""
    merged_prereq = _make_pr(PR_LOWER, "merged", base_ref="feat/old-stack")
    active_main = _make_pr(PR_UPPER)

    decision = classify_primary_pr_target([merged_prereq, active_main])

    assert decision.targets_non_default_branch is False, (
        "An active PR targeting the default branch must take precedence over a "
        "merged prerequisite."
    )
    assert decision.base_ref_name == "main", (
        "Active PR metadata must supply the recorded base ref."
    )


def test_cross_repository_pr_does_not_create_stack_edge() -> None:
    """Forked branch names matching another PR must not establish a stack edge."""
    lower = _make_pr(PR_LOWER)
    fork_pr = _make_pr(PR_UPPER, base_ref="feat/base")

    selected = select_primary_pr([lower, fork_pr], _make_stack(lower_cross_repo=True))
    assert selected == lower, (
        "Without a proven non-fork stack edge, deterministic URL tie-break applies."
    )


@pytest.mark.asyncio
async def test_collector_reconcile_persists_primary_pr_target_and_terminal_facts() -> (
    None
):
    """Collector persists primary PR target facts across terminal exits."""
    store, collector = _collector_with_cached_pr(
        _make_pr(PR_LOWER),
        _make_pr(PR_UPPER, "draft", base_ref="feat/base"),
    )
    collector.pr_stack_cache.update(_make_stack())

    await collector.reconcile(
        Catalogue(
            ok=True,
            workspace_id="workspace",
            sessions=[
                RawSession(
                    id="stacked-session",
                    pull_requests=[
                        RawPR(url=PR_LOWER, status="open"),
                        RawPR(url=PR_UPPER, status="draft"),
                    ],
                ),
                RawSession(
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
    catalogue = Catalogue(
        ok=True,
        workspace_id="workspace",
        sessions=[
            RawSession(
                id="first-seen-terminal",
                pull_requests=[RawPR(url=PR_FIRST_TERMINAL, status="merged")],
            ),
            RawSession(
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
    cache = DefaultBranchCache(
        clock=lambda: now[0], wall_clock=lambda: now[0], ttl_seconds=60.0
    )
    cache.remember("example/project", "main")
    collector.default_branch_cache = cache
    requested = _capture_lookups(monkeypatch, collector)
    catalogue = Catalogue(
        ok=True,
        workspace_id="workspace",
        sessions=[
            RawSession(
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
    collector.pr_cache[PR_LOWER] = _make_pr(
        PR_LOWER, base_ref="feat/target", default_branch=None
    )
    collector.pr_cache[sibling] = _make_pr(
        sibling, "merged", base_ref="main", default_branch="develop"
    )

    await collector.reconcile(
        Catalogue(
            ok=True,
            workspace_id="workspace",
            sessions=[
                RawSession(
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
            Catalogue(
                ok=True,
                workspace_id="workspace",
                sessions=[
                    RawSession(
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
