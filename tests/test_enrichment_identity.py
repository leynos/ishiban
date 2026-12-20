"""Reject valid enrichment evidence returned for a different stored session."""

import typing as typ
from unittest import mock

import pytest
from enrichment_boundary_support import retained_state
from storage_support import opened_store
from test_collector_enrichment import _seed_family_and_solo
from test_collector_enrichment_review import _family_catalogue

from ishiban.activity_enrichment import CollectorEnricher, EnrichmentCounts
from ishiban.domain import ObservedSession
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.session_show import SessionShowMetadata

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(
            ObservedSession(
                session_id="child", state="idle", source="persisted", freshness="synced"
            ),
            id="activity",
        ),
        pytest.param(
            SessionShowMetadata("child", None, None, "2026-11-08T16:26:01.199Z"),
            id="recency",
        ),
    ],
)
async def test_sweep_rejects_another_family_members_evidence(
    tmp_path: Path, reply: ObservedSession | SessionShowMetadata
) -> None:
    """Neither the requested parent nor its equally eligible child may change."""
    async with opened_store(tmp_path) as store:
        generation, _ = await _seed_family_and_solo(store)
        enricher = CollectorEnricher(store, "leynos")
        enricher.replace_catalogue(_family_catalogue())
        before = await store.snapshot()
        retained = await retained_state(store, tmp_path)
        # Both rows have the same execution fences. A storage guard alone can
        # accept the child's activity or apply its history to the parent.
        crossed = mock.AsyncMock(
            side_effect=lambda session_id, *_args: (
                reply if session_id == "root" else None
            )
        )
        unavailable = mock.AsyncMock(return_value=None)
        readers = (
            InjectedReaderPorts(crossed, unavailable)
            if isinstance(reply, ObservedSession)
            else InjectedReaderPorts(unavailable, crossed)
        )
        counts = await enricher.enrich_once(generation, readers=readers)
        crossed.assert_any_await("root", mock.ANY, mock.ANY)
        assert counts == EnrichmentCounts(0, 0), "Reject the crossed reply."
        assert await store.snapshot() == before, "Preserve every projection."
        assert await retained_state(store, tmp_path) == retained, (
            "Leave the journal, cursor and activity sidecar unchanged."
        )
