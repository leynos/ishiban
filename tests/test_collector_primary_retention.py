"""Retain the persisted primary PR while stack facts are unavailable."""

import asyncio
import typing as typ

import pytest
from github_lookup_support import partial_lookup
from storage_support import as_snapshot, opened_store
from test_primary_pr_target import PR_LOWER, PR_UPPER, _make_pr, _make_stack

from ishiban.collector import Collector
from ishiban.collector_enrichment import (
    read_session_projections,
    retained_primary_urls,
)
from ishiban.domain import PullRequestStackFacts
from ishiban.github_pr import PullRequestLookupResult
from ishiban.protocol import Catalogue, RawPR, RawSession

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.storage import Store

SECOND_LOWER = "https://github.com/example/project/pull/20"
SECOND_UPPER = "https://github.com/example/project/pull/21"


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
async def test_collector_retains_persisted_primary_without_stack_facts(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A restart without stack facts keeps the persisted primary PR."""
    lower_record = _make_pr(PR_LOWER, "merged")
    upper_record = _make_pr(PR_UPPER, "merged", base_ref="feat/base")
    async with opened_store(tmp_path) as store:
        catalogue = Catalogue(
            ok=True,
            workspace_id=store.workspace_id,
            sessions=[
                RawSession(
                    id="stacked-session",
                    pull_requests=[
                        RawPR(url=PR_LOWER, status="merged"),
                        RawPR(url=PR_UPPER, status="merged"),
                    ],
                )
            ],
        )
        first = Collector(store, "workspace")
        first.pr_stack_cache.update(_make_stack())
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

        restarted = Collector(store, "workspace")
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


class _ProjectionStore:
    """Return persisted projections without any catalogue writes."""

    workspace_id = "workspace"

    def __init__(self, projections: dict[str, dict[str, object]]) -> None:
        """Bind one projection per session identity."""
        self._projections = projections

    async def session_projection(self, session_id: str) -> dict[str, object] | None:
        """Return the projection for one session.

        Returns
        -------
        dict of str to object or None
            The persisted projection, when one was supplied.
        """
        for identifier, projection in self._projections.items():
            if identifier == session_id:
                return projection
        return None


@pytest.mark.asyncio
async def test_previous_primary_lookup_scopes_stack_evidence_per_session() -> None:
    """One session's stack facts must not discard another's persisted primary."""
    catalogue = Catalogue(
        ok=True,
        workspace_id="workspace",
        sessions=[
            RawSession(
                id="stacked",
                pull_requests=[RawPR(url=PR_LOWER, status="opens")],
            ),
            RawSession(
                id="unevidenced",
                pull_requests=[RawPR(url=SECOND_LOWER, status="open")],
            ),
        ],
    )
    store = _ProjectionStore({
        "stacked": {"primaryPrUrl": PR_LOWER},
        "unevidenced": {"primaryPrUrl": SECOND_LOWER},
    })
    collector = Collector(typ.cast("Store", store), "workspace")
    collector.pr_stack_cache[PR_LOWER] = _make_stack()[PR_LOWER]

    projections = await read_session_projections(store, catalogue)
    previous = retained_primary_urls(catalogue, projections, collector.pr_stack_cache)

    assert previous == {"unevidenced": SECOND_LOWER}, (
        "Only sessions without their own stack evidence may reuse a persisted primary."
    )


@pytest.mark.asyncio
async def test_partial_enrichment_retains_the_other_sessions_primary(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A partial restart keeps the primary of the session without fresh facts."""
    async with opened_store(tmp_path) as store:
        catalogue = Catalogue(
            ok=True,
            workspace_id=store.workspace_id,
            sessions=[
                RawSession(
                    id="first",
                    pull_requests=[
                        RawPR(url=PR_LOWER, status="merged"),
                        RawPR(url=PR_UPPER, status="merged"),
                    ],
                ),
                RawSession(
                    id="second",
                    pull_requests=[
                        RawPR(url=SECOND_LOWER, status="merged"),
                        RawPR(url=SECOND_UPPER, status="merged"),
                    ],
                ),
            ],
        )
        records = {
            PR_LOWER: _make_pr(PR_LOWER, "merged"),
            PR_UPPER: _make_pr(PR_UPPER, "merged", base_ref="feat/base"),
            SECOND_LOWER: _make_pr(SECOND_LOWER, "merged"),
            SECOND_UPPER: _make_pr(
                SECOND_UPPER, "merged", base_ref="feat/second-child"
            ),
        }
        first = Collector(store, "workspace")
        first.pr_stack_cache.update(_make_stack())
        first.pr_stack_cache.update(_second_stack())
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

        restarted = Collector(store, "workspace")
        restarted.pr_stack_cache.update(_make_stack())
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
