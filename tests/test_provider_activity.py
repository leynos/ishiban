"""Verify secondary activity outcomes through the collector and a real journal."""

import logging
import typing as typ
from unittest import mock

import pytest
from storage_support import opened_store
from test_peer_native_status import _publish

from ishiban import diagnostics
from ishiban.activity_enrichment import CollectorEnricher
from ishiban.domain import ObservedSession, SessionProjection, SessionShowMetadata
from ishiban.enrichment_candidates import RecencyCandidate, UnknownActivityCandidate
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.provider_enrichment import ProviderEnrichment
from ishiban.session_read_diagnostics import READ_EVENTS
from ishiban.session_read_results import ReadEvents, ReadResult, ReadStatus
from ishiban.session_reads import ReadCapabilities, SessionReads
from ishiban.storage.session_queries import session_queries

if typ.TYPE_CHECKING:
    from pathlib import Path


def _outcome(public: str, status: ReadStatus) -> ReadResult[ObservedSession]:
    """Keep a valid payload on stale reads to expose status-blind commits.

    Returns
    -------
    ReadResult[ObservedSession]
        For example, a missing session carries no activity.
    """
    if status not in {ReadStatus.AVAILABLE, ReadStatus.STALE}:
        return ReadResult(status, 0)
    observed = ObservedSession(
        public, state="idle", source="persisted", freshness="synced"
    )
    return ReadResult(status, 0, observed)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", list(ReadStatus))
@pytest.mark.parametrize("instrumented", [True, False])
async def test_secondary_activity_outcome(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    status: ReadStatus,
    *,
    instrumented: bool,
) -> None:
    """Only available evidence can commit, even if a stale response retains data."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        public = await _publish(store, [])
        reads = SessionReads(
            session_queries(store),
            {("peer", "remote"): ReadCapabilities(activity=mock.AsyncMock())},
            events=READ_EVENTS if instrumented else ReadEvents(),
        )
        enricher = CollectorEnricher(store, "workspace", owner_reads=reads)
        legacy = mock.AsyncMock()
        before = await store.snapshot()
        with (
            mock.patch.object(
                SessionReads, "activity_result", return_value=_outcome(public, status)
            ) as read,
            caplog.at_level(logging.DEBUG, logger=diagnostics.COLLECTOR),
        ):
            counts = await enricher.enrich_once(
                generation, readers=InjectedReaderPorts(legacy, legacy)
            )
        legacy.assert_not_awaited()
        read.assert_awaited_once_with(public, mock.ANY)
        after = await store.snapshot()
    records = [
        record.getMessage()
        for record in caplog.records
        if record.name == diagnostics.COLLECTOR
        and record.getMessage().startswith("operation=provider_activity ")
    ]
    if status is ReadStatus.AVAILABLE:
        assert counts.activity_enriched == 1, "Commit verified owner evidence."
        assert before != after, "Publish the quiet commit."
        assert not records, "A commit is not a skipped read."
    else:
        assert counts.activity_enriched == 0, "Only available activity can commit."
        assert before == after, "Preserve the projection and journal cursor."
        expected = (
            f"operation=provider_activity category={status.value} "
            f"provider_tag={diagnostics.identity_tag('peer')} "
            f"session_tag={diagnostics.identity_tag(public)}"
        )
        assert records == ([expected] if instrumented else []), (
            "Only the injected reporter may emit a provider activity diagnostic."
        )
    assert isinstance(read.await_args_list[0].args[1], SessionProjection), (
        "Pass typed evidence to the owner."
    )


@pytest.mark.asyncio
async def test_rejected_peer_evidence_is_quiet(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Silent ports must neither log nor commit a stale payload on either route."""
    scope = mock.Mock()
    scope.reads.events = ReadEvents()
    scope.reads.activity_result = mock.AsyncMock(
        return_value=_outcome("public", ReadStatus.STALE)
    )
    metadata = SessionShowMetadata("external", None, None, None)
    scope.reads.lookup = mock.AsyncMock(
        return_value=ReadResult(ReadStatus.STALE, 0, metadata)
    )
    route = ProviderEnrichment(scope, mock.Mock())
    caplog.clear()
    with (
        caplog.at_level(logging.DEBUG),
        mock.patch.object(
            ProviderEnrichment, "commits", new_callable=mock.PropertyMock
        ) as commits,
    ):
        activity = await route.activity(
            UnknownActivityCandidate(
                "public", 0, is_archived=False, last_message_at=1.0
            )
        )
        recency = await route.enrich_recency(
            RecencyCandidate("public", 0, root_archived=False, last_message_at=1.0)
        )
        diagnostics.get_logger("root").flush_handlers()
    commits.assert_not_called()
    assert (activity, recency) == (0, 0), "Reject both stale payloads."
    assert not caplog.records, "Only the injected reporter can log rejected reads."
