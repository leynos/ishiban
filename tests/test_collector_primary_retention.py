"""Retain the persisted primary PR while stack facts are unavailable."""

import asyncio
import typing as typ

import pytest
from github_lookup_support import partial_lookup
from storage_support import as_snapshot, opened_store
from test_primary_pr_target import PR_LOWER, PR_UPPER, _make_pr, _make_stack

from ishiban.collector import Collector, CollectorOptions
from ishiban.domain import PullRequestStackFacts
from ishiban.github_pr import PullRequestLookupResult
from ishiban.observation import CataloguePage as Catalogue
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.observation import PullRequestSummary as RawPR

if typ.TYPE_CHECKING:
    import pathlib

SECOND_LOWER = "https://github.com/example/project/pull/20"
SECOND_UPPER = "https://github.com/example/project/pull/21"


def _catalogue(workspace_id: str, prs_by_session: dict[str, list[RawPR]]) -> Catalogue:
    """Build a workspace catalogue from explicit session associations.

    For example, ``_catalogue("workspace", {"first": [RawPR(url=PR_UPPER)]})``
    produces one session whose only associated PR is the upper PR.

    Returns
    -------
    Catalogue
        The requested sessions in insertion order.
    """
    return Catalogue(
        ok=True,
        workspace_id=workspace_id,
        sessions=[
            RawSession(id=session_id, pull_requests=prs)
            for session_id, prs in prs_by_session.items()
        ],
    )


def _second_stack() -> dict[str, PullRequestStackFacts]:
    """Return a second independent two-PR stack.

    Returns
    -------
    dict of str to PullRequestStackFacts
        Stack facts keyed by the second session's PR URLs.
    """
    return {
        SECOND_LOWER: PullRequestStackFacts(
            repository="example/project",
            base_ref_name="main",
            head_ref_name="feat/second",
            is_same_repository=True,
        ),
        SECOND_UPPER: PullRequestStackFacts(
            repository="example/project",
            base_ref_name="feat/second",
            head_ref_name="feat/second-child",
            is_same_repository=True,
        ),
    }


@pytest.mark.asyncio
async def test_collector_retains_primary_url_without_a_base_ref(
    tmp_path: pathlib.Path,
) -> None:
    """A persisted URL alone wins a lifecycle tie after a restart."""
    async with opened_store(tmp_path) as store:
        first = Collector.primary(
            store, "workspace", options=CollectorOptions(github=False)
        )
        first.generation = await store.begin_generation()
        await first.reconcile(
            _catalogue(
                store.workspace_id,
                {"stacked-session": [RawPR(url=PR_UPPER, status="merged")]},
            )
        )
        initial = as_snapshot(await store.snapshot())["sessions"][0]
        assert initial["primaryPrUrl"] == PR_UPPER, (
            "The first catalogue must persist its only associated PR as primary."
        )
        assert initial["primaryPrBaseRef"] is None, (
            "A catalogue without enrichment must leave the base ref unknown."
        )

        restarted = Collector.primary(
            store, "workspace", options=CollectorOptions(github=False)
        )
        restarted.generation = first.generation
        await restarted.reconcile(
            _catalogue(
                store.workspace_id,
                {
                    "stacked-session": [
                        RawPR(url=PR_LOWER, status="merged"),
                        RawPR(url=PR_UPPER, status="merged"),
                    ]
                },
            )
        )
        retained = as_snapshot(await store.snapshot())["sessions"][0]
        assert retained["primaryPrUrl"] == PR_UPPER, (
            "A missing base ref must not discard the persisted primary URL."
        )
        assert retained["primaryPrBaseRef"] is None, (
            "Retaining the primary URL must not invent a base ref."
        )

        await restarted.reconcile(
            _catalogue(
                store.workspace_id,
                {
                    "stacked-session": [
                        RawPR(url=PR_LOWER, status="open"),
                        RawPR(url=PR_UPPER, status="merged"),
                    ]
                },
            )
        )
        promoted = as_snapshot(await store.snapshot())["sessions"][0]
    assert promoted["primaryPrUrl"] == PR_LOWER, (
        "A stronger lifecycle rank must replace the retained primary."
    )


@pytest.mark.asyncio
async def test_collector_retains_persisted_primary_without_stack_facts(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A restart without stack facts keeps the persisted primary PR."""
    lower_record = _make_pr(PR_LOWER, "merged")
    upper_record = _make_pr(PR_UPPER, "merged", base_ref="feat/base")
    async with opened_store(tmp_path) as store:
        catalogue = _catalogue(
            store.workspace_id,
            {
                "stacked-session": [
                    RawPR(url=PR_LOWER, status="merged"),
                    RawPR(url=PR_UPPER, status="merged"),
                ]
            },
        )
        first = Collector.primary(store, "workspace")
        first.enrichment.pr_stack_cache.update(_make_stack())
        first.generation = await store.begin_generation()

        async def enriched(urls: list[str]) -> PullRequestLookupResult:
            """Return both enriched PR records.

            Returns
            -------
            PullRequestLookupResult
                Cached records with explicit base refs.
            """
            _ = urls
            await asyncio.sleep(0)
            return PullRequestLookupResult(
                records={PR_LOWER: lower_record, PR_UPPER: upper_record},
                is_partial=False,
            )

        monkeypatch.setattr(first, "_lookup_pull_requests", enriched)
        await first.reconcile(catalogue)
        after_first = as_snapshot(await store.snapshot())["sessions"][0]
        assert after_first["primaryPrUrl"] == PR_UPPER, (
            "Stack facts must select the dependent PR as primary."
        )

        restarted = Collector.primary(store, "workspace")
        restarted.generation = first.generation

        monkeypatch.setattr(restarted, "_lookup_pull_requests", partial_lookup(None))
        await restarted.reconcile(catalogue)
        after_restart = as_snapshot(await store.snapshot())["sessions"][0]

    assert after_restart["primaryPrUrl"] == PR_UPPER, (
        "A restart without stack facts must retain the persisted primary."
    )
    assert after_restart["primaryPrBaseRef"] == "feat/base", (
        "Retention must keep the persisted base ref from the same PR."
    )


@pytest.mark.asyncio
async def test_partial_stack_facts_retain_the_persisted_primary(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the lower PR's facts must not discard the persisted upper primary."""
    async with opened_store(tmp_path) as store:
        catalogue = _catalogue(
            store.workspace_id,
            {
                "stacked-session": [
                    RawPR(url=PR_LOWER, status="merged"),
                    RawPR(url=PR_UPPER, status="merged"),
                ]
            },
        )
        first = Collector.primary(store, "workspace")
        first.enrichment.pr_stack_cache.update(_make_stack())
        first.generation = await store.begin_generation()

        async def enriched(urls: list[str]) -> PullRequestLookupResult:
            """Return both enriched PR records.

            Returns
            -------
            PullRequestLookupResult
                Complete records with explicit base refs.
            """
            _ = urls
            await asyncio.sleep(0)
            return PullRequestLookupResult(
                records={
                    PR_LOWER: _make_pr(PR_LOWER, "merged"),
                    PR_UPPER: _make_pr(PR_UPPER, "merged", base_ref="feat/base"),
                },
                is_partial=False,
            )

        monkeypatch.setattr(first, "_lookup_pull_requests", enriched)
        await first.reconcile(catalogue)
        after_first = as_snapshot(await store.snapshot())["sessions"][0]
        assert after_first["primaryPrUrl"] == PR_UPPER, (
            "Complete stack facts must select the dependent PR as primary."
        )

        restarted = Collector.primary(store, "workspace")
        restarted.enrichment.pr_stack_cache[PR_LOWER] = _make_stack()[PR_LOWER]
        restarted.generation = first.generation

        async def lower_only(urls: list[str]) -> PullRequestLookupResult:
            """Return only the lower PR record.

            Returns
            -------
            PullRequestLookupResult
                Partial records with an explicit failure category.
            """
            _ = urls
            await asyncio.sleep(0)
            return PullRequestLookupResult(
                records={PR_LOWER: _make_pr(PR_LOWER, "merged")},
                is_partial=True,
                failure="cli",
            )

        monkeypatch.setattr(restarted, "_lookup_pull_requests", lower_only)
        await restarted.reconcile(catalogue)
        after_restart = as_snapshot(await store.snapshot())["sessions"][0]

    assert after_restart["primaryPrUrl"] == PR_UPPER, (
        "Incomplete stack facts must retain the persisted primary."
    )
    assert after_restart["primaryPrBaseRef"] == "feat/base", (
        "Retention must keep the persisted base ref from the same PR."
    )


@pytest.mark.asyncio
async def test_partial_enrichment_retains_the_other_sessions_primary(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A partial restart keeps the primary of the session without fresh facts."""
    async with opened_store(tmp_path) as store:
        catalogue = _catalogue(
            store.workspace_id,
            {
                "first": [
                    RawPR(url=PR_LOWER, status="merged"),
                    RawPR(url=PR_UPPER, status="merged"),
                ],
                "second": [
                    RawPR(url=SECOND_LOWER, status="merged"),
                    RawPR(url=SECOND_UPPER, status="merged"),
                ],
            },
        )
        records = {
            PR_LOWER: _make_pr(PR_LOWER, "merged"),
            PR_UPPER: _make_pr(PR_UPPER, "merged", base_ref="feat/base"),
            SECOND_LOWER: _make_pr(SECOND_LOWER, "merged"),
            SECOND_UPPER: _make_pr(
                SECOND_UPPER, "merged", base_ref="feat/second-child"
            ),
        }
        first = Collector.primary(store, "workspace")
        first.enrichment.pr_stack_cache.update(_make_stack())
        first.enrichment.pr_stack_cache.update(_second_stack())
        first.generation = await store.begin_generation()

        async def enriched(urls: list[str]) -> PullRequestLookupResult:
            """Return both sessions' enriched PR records.

            Returns
            -------
            PullRequestLookupResult
                Complete records with explicit base refs.
            """
            _ = urls
            await asyncio.sleep(0)
            return PullRequestLookupResult(records=records, is_partial=False)

        monkeypatch.setattr(first, "_lookup_pull_requests", enriched)
        await first.reconcile(catalogue)
        after_first = {
            session["sessionId"]: session["primaryPrUrl"]
            for session in as_snapshot(await store.snapshot())["sessions"]
        }
        assert after_first == {"first": PR_UPPER, "second": SECOND_UPPER}, (
            "Each session's stack facts must select its dependent PR."
        )

        restarted = Collector.primary(store, "workspace")
        restarted.enrichment.pr_stack_cache.update(_make_stack())
        restarted.generation = first.generation

        monkeypatch.setattr(restarted, "_lookup_pull_requests", partial_lookup("cli"))
        await restarted.reconcile(catalogue)
        after_restart = {
            session["sessionId"]: session["primaryPrUrl"]
            for session in as_snapshot(await store.snapshot())["sessions"]
        }

    assert after_restart["first"] == PR_UPPER, (
        "The session with fresh stack facts must keep its proven primary."
    )
    assert after_restart["second"] == SECOND_UPPER, (
        "A session without fresh facts must retain its persisted primary."
    )
