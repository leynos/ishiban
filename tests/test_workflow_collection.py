"""Verify multi-PR workflow decisions through collector and durable projection."""

import typing as typ

import pytest
from storage_support import as_snapshot, opened_store

from ishiban.collector import Collector, CollectorOptions
from ishiban.domain import PullRequest
from ishiban.observation import CataloguePage as Catalogue
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.observation import PullRequestSummary as RawPR

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("facts", "expected_stage"),
    [
        ([("closed", "Abandoned"), ("merged", "Replacement")], "merged"),
        ([("draft", "First draft"), ("open", "Ship parser")], "refine"),
        (
            [("draft", "First draft"), ("open", "Ship parser"), ("unknown", None)],
            "refine",
        ),
        ([("open", "Ship parser"), ("unknown", None)], "unclassified"),
    ],
    ids=[
        "mixed-terminal",
        "mixed-active",
        "mixed-active-with-unknown",
        "single-active-with-unknown",
    ],
)
async def test_collector_persists_multi_pr_stage(
    tmp_path: pathlib.Path,
    facts: list[tuple[str, str | None]],
    expected_stage: str,
) -> None:
    """Explicit multi-PR lifecycle evidence reaches the stored board stage."""
    async with opened_store(tmp_path) as store:
        collector = Collector.primary(
            store, "leynos", options=CollectorOptions(github=False)
        )
        collector.generation = await store.begin_generation()
        associations: list[RawPR] = []
        for index, (status, title) in enumerate(facts, start=1):
            url = f"https://github.com/leynos/ishiban/pull/{index}"
            associations.append(RawPR(url=url, status=status))
            collector.enrichment.pr_cache[url] = PullRequest(
                url=url, status=status, title=title
            )
        await collector.reconcile(
            Catalogue(
                ok=True,
                workspace_id=store.workspace_id,
                sessions=[
                    RawSession(id="multi-pr-session", pull_requests=associations)
                ],
            )
        )
        session = as_snapshot(await store.snapshot())["sessions"][0]
        assert session["stage"] == expected_stage, (
            "Collector stage classification must survive journal projection."
        )
