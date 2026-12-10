"""Catalogue projection and provenance contracts."""

import typing as typ

import pytest
from storage_support import as_events, as_snapshot, opened_store

from ishiban.domain import CatalogueEntry, PullRequest

if typ.TYPE_CHECKING:
    from pathlib import Path


def entry(
    *,
    title: str = "Compiler repair",
    parent_session_id: str | None = None,
    created_at: str | None = None,
) -> CatalogueEntry:
    """Create one explicit pull-request association for catalogue tests.

    Returns
    -------
    CatalogueEntry
        A draft Plan pull request classified as a building session.
    """
    return CatalogueEntry(
        session_id="s1",
        machine_id="m1",
        title=title,
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="initial-spike",
        pull_requests=[
            PullRequest(
                "https://github.com/leynos/ishiban/pull/1", "draft", "Plan: storage"
            )
        ],
        stage="building",
        stage_reason="The associated pull request is a draft without the Plan prefix.",
        parent_session_id=parent_session_id,
        created_at=created_at,
    )


def _stacked_entry(
    *,
    base_ref_name: str,
    has_non_default: bool,
    default_branch: str = "main",
    pr_url: str = "https://github.com/leynos/ishiban/pull/2",
) -> CatalogueEntry:
    """Build one draft stacked PR entry targeting ``base_ref_name``.

    Returns
    -------
    CatalogueEntry
        A building session whose single draft PR targets ``base_ref_name``.
    """
    return CatalogueEntry(
        session_id="s1",
        machine_id="m1",
        title="Stacked feature",
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="feat/child",
        pull_requests=[
            PullRequest(
                pr_url,
                "draft",
                "Stacked work",
                base_ref_name=base_ref_name,
                default_branch_name=default_branch,
            )
        ],
        stage="building",
        stage_reason="Non-plan PR is a draft.",
        primary_pr_url=pr_url,
        primary_pr_base_ref=base_ref_name,
        primary_pr_default_branch=default_branch,
        has_non_default_pr_target=has_non_default,
    )


@pytest.mark.asyncio
async def test_catalogue_updates_emit_only_when_the_projection_changes(
    tmp_path: Path,
) -> None:
    """Repeated identical enrichment is a no-op and never changes evidence."""
    async with opened_store(tmp_path) as store:
        await store.begin_generation()
        await store.begin_generation()
        first_cursor = await store.catalogue(entry(), generation=2)
        duplicate_cursor = await store.catalogue(entry(), generation=2)
        snapshot = as_snapshot(await store.snapshot())
        history = as_events(await store.events(after=0))

    assert first_cursor == 3, (
        "Repeated identical enrichment is a no-op and never changes evidence."
    )
    assert duplicate_cursor is None, (
        "Repeated identical enrichment is a no-op and never changes evidence."
    )
    assert snapshot["sessions"][0]["stage"] == "building", (
        "Repeated identical enrichment is a no-op and never changes evidence."
    )
    assert snapshot["sessions"][0]["lastEvidenceGeneration"] is None, (
        "Repeated identical enrichment is a no-op and never changes evidence."
    )
    assert snapshot["sessions"][0]["lastMetadataGeneration"] == 2, (
        "Repeated identical enrichment is a no-op and never changes evidence."
    )
    assert len(history) == 3, (
        "Repeated identical enrichment is a no-op and never changes evidence."
    )
    assert history[-1]["source"] == "lody.catalogue", (
        "Repeated identical enrichment is a no-op and never changes evidence."
    )


@pytest.mark.asyncio
async def test_catalogue_persists_family_link_without_collapsing_raw_sessions(
    tmp_path: Path,
) -> None:
    """A child's parent and own creation time remain durable raw facts."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        first = await store.catalogue(
            entry(parent_session_id="root", created_at="2026-11-05T14:55:35.407Z"),
            generation,
        )
        duplicate = await store.catalogue(
            entry(parent_session_id="root", created_at="2026-11-05T14:55:35.407Z"),
            generation,
        )
        snapshot = as_snapshot(await store.snapshot())
        history = as_events(await store.events(0))
    session = snapshot["sessions"][0]
    assert session["parentSessionId"] == "root", (
        "The public raw projection must retain its authoritative family link."
    )
    assert session["createdAt"] == "2026-11-05T14:55:35.407Z", (
        "The child's own creation time must survive storage."
    )
    assert first is not None, "A new family link must append one event."
    assert duplicate is None, "An unchanged link must not append another event."
    assert history[-1]["projection"]["sessionId"] == "s1", (
        "The journal must still address the raw child identity."
    )


@pytest.mark.asyncio
async def test_catalogue_refresh_does_not_overwrite_observed_session_state(
    tmp_path: Path,
) -> None:
    """Repository enrichment updates metadata while preserving live evidence."""
    from ishiban.domain import Envelope, ObservedSession, Turn

    async with opened_store(tmp_path) as store:
        await store.begin_generation()
        await store.begin_generation()
        await store.ingest(
            Envelope(
                1,
                "stream-1",
                1,
                1_700_000_000_001,
                "w1",
                "session.changed",
                "s1",
                ObservedSession(
                    session_id="s1",
                    machine_id="m1",
                    title="Compiler repair",
                    archived=False,
                    state="running",
                    source="persisted",
                    freshness="synced",
                    latest_turn=Turn("u1", "running"),
                    active_turns=[Turn("u1", "running")],
                ),
            ),
            generation=2,
        )
        await store.catalogue(entry(title="Catalogue title"), generation=2)
        session = as_snapshot(await store.snapshot())["sessions"][0]

    assert session["state"] == "running", (
        "Repository enrichment updates metadata while preserving live evidence."
    )
    latest_turn = session["latestTurn"]
    assert latest_turn is not None, (
        "Repository enrichment updates metadata while preserving live evidence."
    )
    assert latest_turn["userTurnId"] == "u1", (
        "Repository enrichment updates metadata while preserving live evidence."
    )
    assert session["title"] == "Catalogue title", (
        "Repository enrichment updates metadata while preserving live evidence."
    )
    assert session["repoFullName"] == "leynos/ishiban", (
        "Repository enrichment updates metadata while preserving live evidence."
    )
    assert session["lastEvidenceGeneration"] == 2, (
        "Repository enrichment updates metadata while preserving live evidence."
    )


@pytest.mark.asyncio
async def test_catalogue_persists_and_retargets_primary_pr_target(
    tmp_path: Path,
) -> None:
    """Primary PR target metadata persists and updates cleanly on retargeting."""
    non_default = _stacked_entry(base_ref_name="feat/parent", has_non_default=True)
    retargeted = _stacked_entry(base_ref_name="main", has_non_default=False)

    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        first = await store.catalogue(non_default, generation=generation)
        duplicate = await store.catalogue(non_default, generation=generation)
        before_retarget = as_snapshot(await store.snapshot())["sessions"][0]
        changed = await store.catalogue(retargeted, generation=generation)
        after_retarget = as_snapshot(await store.snapshot())["sessions"][0]

    assert first is not None, "Initial non-default target metadata must commit."
    assert duplicate is None, "Unchanged target metadata must not append an event."
    assert before_retarget["hasNonDefaultPrTarget"] is True, (
        "Snapshot must expose non-default primary PR target status."
    )
    assert before_retarget["primaryPrBaseRef"] == "feat/parent", (
        "Snapshot must expose the primary PR base branch."
    )
    assert before_retarget["primaryPrDefaultBranch"] == "main", (
        "Snapshot must expose the repository default branch."
    )
    assert changed is not None, "Retargeting a PR onto main must append an event."
    assert after_retarget["hasNonDefaultPrTarget"] is False, (
        "Retargeting onto the default branch must clear the non-default indicator."
    )


@pytest.mark.asyncio
async def test_catalogue_preserves_terminal_target_facts_after_restart(
    tmp_path: Path,
) -> None:
    """A factless restart entry cannot erase a terminal PR's target provenance."""
    with_facts = _stacked_entry(base_ref_name="feat/parent", has_non_default=True)
    without_facts = CatalogueEntry(
        session_id="s1",
        machine_id="m1",
        title="Stacked feature",
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="feat/child",
        pull_requests=[
            PullRequest(
                "https://github.com/leynos/ishiban/pull/2", "merged", "Stacked work"
            )
        ],
        stage="merged",
        stage_reason="All associated PRs are merged.",
        primary_pr_url="https://github.com/leynos/ishiban/pull/2",
    )

    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.catalogue(with_facts, generation=generation)
        await store.catalogue(without_facts, generation=generation)
        session = as_snapshot(await store.snapshot())["sessions"][0]

    assert session["primaryPrBaseRef"] == "feat/parent", (
        "A restart without cached terminal facts must retain the persisted base ref."
    )
    assert session["primaryPrDefaultBranch"] == "main", (
        "A restart must retain the persisted repository default branch."
    )
    assert session["hasNonDefaultPrTarget"] is True, (
        "A restart must retain the non-default target indicator."
    )
    session_data = typ.cast("dict[str, object]", session)
    requests = typ.cast("list[dict[str, object]]", session_data["pullRequests"])
    request = requests[0]
    assert request["baseRefName"] == "feat/parent", (
        "A restart must retain the per-PR base branch for inspector reuse."
    )
    assert request["defaultBranchName"] == "main", (
        "A restart must retain the per-PR default branch for inspector reuse."
    )


@pytest.mark.asyncio
async def test_catalogue_does_not_retain_facts_for_a_changed_primary_pr(
    tmp_path: Path,
) -> None:
    """A factless new primary PR must not inherit another PR's target."""
    with_facts = _stacked_entry(base_ref_name="feat/parent", has_non_default=True)
    changed_url = "https://github.com/leynos/ishiban/pull/99"
    changed = CatalogueEntry(
        session_id="s1",
        machine_id="m1",
        title="Stacked feature",
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="feat/child",
        pull_requests=[PullRequest(changed_url, "merged", "Other work")],
        stage="merged",
        stage_reason="All associated PRs are merged.",
        primary_pr_url=changed_url,
    )

    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.catalogue(with_facts, generation=generation)
        await store.catalogue(changed, generation=generation)
        session = as_snapshot(await store.snapshot())["sessions"][0]

    assert session["primaryPrUrl"] == changed_url, (
        "The projection must record the current primary PR identity."
    )
    assert session["primaryPrBaseRef"] is None, (
        "A different primary PR must not inherit retained target facts."
    )
    assert session["primaryPrDefaultBranch"] is None, (
        "A different primary PR must not inherit a retained default branch."
    )
    assert session["hasNonDefaultPrTarget"] is False, (
        "A different primary PR must not inherit a non-default indicator."
    )


@pytest.mark.asyncio
async def test_catalogue_reclassifies_retained_facts_with_a_refreshed_default(
    tmp_path: Path,
) -> None:
    """A refreshed repository default reclassifies a retained terminal base."""
    pr_url = "https://github.com/leynos/ishiban/pull/2"
    with_facts = _stacked_entry(
        base_ref_name="release/1.0",
        has_non_default=True,
        default_branch="master",
        pr_url=pr_url,
    )
    refreshed = CatalogueEntry(
        session_id="s1",
        machine_id="m1",
        title="Stacked feature",
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="feat/child",
        pull_requests=[
            PullRequest(
                pr_url,
                "merged",
                "Stacked work",
                default_branch_name="main",
            )
        ],
        stage="merged",
        stage_reason="All associated PRs are merged.",
        primary_pr_url=pr_url,
        primary_pr_default_branch="main",
    )

    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.catalogue(with_facts, generation=generation)
        await store.catalogue(refreshed, generation=generation)
        session = as_snapshot(await store.snapshot())["sessions"][0]

    assert session["primaryPrBaseRef"] == "release/1.0", (
        "The terminal base ref must survive the restart."
    )
    assert session["primaryPrDefaultBranch"] == "main", (
        "The refreshed repository default must replace the retained one."
    )
    assert session["hasNonDefaultPrTarget"] is True, (
        "The retained base must be reclassified against the refreshed default."
    )
