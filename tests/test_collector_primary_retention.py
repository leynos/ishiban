"""Retain the persisted primary PR while stack facts are unavailable."""

import asyncio
import typing as typ

import pytest
from storage_support import as_snapshot, opened_store
from test_primary_pr_target import PR_LOWER, PR_UPPER, _make_pr, _make_stack

from ishiban.collector import Collector
from ishiban.github_pr import _PullRequestLookup
from ishiban.protocol import Catalogue, RawPR, RawSession

if typ.TYPE_CHECKING:
    import pathlib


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

        async def enriched(urls: list[str]) -> _PullRequestLookup:
            """Return both enriched PR records.

            Returns
            -------
            _PullRequestLookup
                Cached records with explicit base refs.
            """
            _ = urls
            await asyncio.sleep(0)
            return _PullRequestLookup(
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

        async def unavailable(urls: list[str]) -> _PullRequestLookup:
            """Report a partial lookup without records.

            Returns
            -------
            _PullRequestLookup
                No records and an explicit partial marker.
            """
            _ = urls
            await asyncio.sleep(0)
            return _PullRequestLookup(records={}, is_partial=True)

        monkeypatch.setattr(restarted, "_lookup_pull_requests", unavailable)
        await restarted.reconcile(catalogue)
        after_restart = as_snapshot(await store.snapshot())["sessions"][0]

    assert after_restart["primaryPrUrl"] == PR_UPPER, (
        "A restart without stack facts must retain the persisted primary."
    )
    assert after_restart["primaryPrBaseRef"] == "feat/base", (
        "Retention must keep the persisted base ref from the same PR."
    )
