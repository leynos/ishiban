"""Check fixed aggregate collector-enrichment diagnostics without identities."""

import logging
import typing as typ
from unittest import mock

import pytest
import test_collector_enrichment as support
from storage_support import opened_store

from ishiban.activity_enrichment import CollectorEnricher
from ishiban.protocol import RawSession

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_nonempty_enrichment_sweep_logs_only_aggregate_counts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """One sweep reports bounded work and elapsed time without session identities."""
    ticks = iter((1000, 1025))
    async with opened_store(tmp_path) as store:
        generation, _ = await support._seed_family_and_solo(store)
        enricher = CollectorEnricher(store, "leynos", clock_ms=ticks.__next__)
        enricher.note_catalogue([
            RawSession(id="root"),
            RawSession(id="child", parent_session_id="root"),
            RawSession(id="solo"),
        ])
        unavailable = mock.AsyncMock(return_value=None)
        with caplog.at_level(logging.INFO, logger="ishiban.activity_enrichment"):
            counts = await enricher.enrich_once(
                generation, read_activity=unavailable, read_show=unavailable
            )
    assert counts.activity_enriched == counts.recency_enriched == 0, (
        "Unavailable readers must commit neither activity nor recency."
    )
    summaries = [
        record.getMessage()
        for record in caplog.records
        if "operation=collector_enrichment" in record.getMessage()
    ]
    assert len(summaries) == 1, "A non-empty sweep needs one aggregate record."
    summary = summaries[0]
    assert summary == (
        "operation=collector_enrichment unknown_candidates=3 recency_candidates=2 "
        "activity_committed=0 recency_committed=0 elapsed_ms=25"
    ), "A sweep summary must report exact aggregate facts without identities."
