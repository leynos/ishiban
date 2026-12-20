"""Check fixed aggregate collector-enrichment diagnostics without identities."""

import logging
import typing as typ
from unittest import mock

import pytest
import test_collector_enrichment as support
import test_collector_enrichment_unknown_fence as fence_support
from storage_support import opened_store

from ishiban.activity_enrichment import CollectorEnricher
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.session_show import ShowReadEvidence
from ishiban.storage.projection_evidence import (
    projection_enrichment_fence,
    projection_message_revision,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


def _sweep_summary(caplog: pytest.LogCaptureFixture) -> str:
    """Return the sole aggregate enrichment record from a captured sweep.

    Returns
    -------
    str
        The bounded identity-free sweep summary.
    """
    summaries = [
        record.getMessage()
        for record in caplog.records
        if "operation=collector_enrichment" in record.getMessage()
    ]
    assert len(summaries) == 1, "A non-empty sweep needs one aggregate record."
    return summaries[0]


def _child_reader_args(reader: mock.AsyncMock) -> tuple[object, ...]:
    """Return the injected reader arguments recorded for the family child.

    Returns
    -------
    tuple[object, ...]
        Captured arguments for the child session.
    """
    return next(call.args for call in reader.await_args_list if call.args[0] == "child")


@pytest.mark.asyncio
async def test_nonempty_enrichment_sweep_logs_only_aggregate_counts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """One sweep reports bounded work and elapsed time without session identities."""
    ticks = iter((1000, 1025))
    async with opened_store(tmp_path) as store:
        generation, _ = await support._seed_family_and_solo(store)
        enricher = CollectorEnricher(store, "leynos", clock_ms=ticks.__next__)
        enricher.replace_catalogue([
            RawSession(id="root"),
            RawSession(id="child", parent_session_id="root"),
            RawSession(id="solo"),
        ])
        unavailable = mock.AsyncMock(return_value=None)
        with caplog.at_level(logging.INFO, logger="ishiban.activity_enrichment"):
            counts = await enricher.enrich_once(
                generation,
                readers=InjectedReaderPorts(unavailable, unavailable),
            )
    assert counts.activity_enriched == counts.recency_enriched == 0, (
        "Unavailable readers must commit neither activity nor recency."
    )
    summary = _sweep_summary(caplog)
    assert summary == (
        "operation=collector_enrichment unknown_candidates=3 recency_candidates=2 "
        "activity_committed=0 recency_committed=0 elapsed_ms=25"
    ), "A sweep summary must report exact aggregate facts without identities."


@pytest.mark.asyncio
async def test_reselected_recency_page_reports_processed_candidate_count(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A quiet activity change adds one recency read to the reported page."""
    async with opened_store(tmp_path) as store:
        generation, _ = await support._seed_family_and_solo(store)
        enricher = CollectorEnricher(store, "leynos")
        enricher.replace_catalogue([
            RawSession(id="root", last_message_at=1_000),
            RawSession(id="child", parent_session_id="root", last_message_at=2_000),
        ])
        show_calls: list[str] = []
        read_show = support._fake_readers(show_calls)[1]
        await enricher.enrich_once(
            generation,
            readers=InjectedReaderPorts(mock.AsyncMock(return_value=None), read_show),
        )
        child = await store.session_projection("child")
        assert child is not None, "The seeded child must remain present."
        assert child["recencyChecked"] is True, (
            "The initial show read must establish checked recency."
        )

        caplog.clear()
        with caplog.at_level(logging.INFO, logger="ishiban.activity_enrichment"):
            counts = await enricher.enrich_once(
                generation,
                readers=InjectedReaderPorts(
                    support._child_turn_reader("fresh-turn"), read_show
                ),
            )
    assert (counts.activity_enriched, counts.recency_enriched) == (1, 1), (
        "The new child turn must invalidate and then refresh its recency."
    )
    assert show_calls.count("child") == 2, (
        "The child must be reselected after the quiet activity commit."
    )
    assert "recency_candidates=1 " in _sweep_summary(caplog), (
        "The aggregate must report the page processed after reselection."
    )


@pytest.mark.parametrize("reader_kind", ["activity", "show"])
@pytest.mark.asyncio
async def test_injected_enrichment_readers_receive_captured_evidence(
    tmp_path: Path, reader_kind: str
) -> None:
    """Injected readers receive the same private evidence as owned readers."""
    async with opened_store(tmp_path) as store:
        generation, basis = await fence_support._seed_child(store)
        await fence_support._set_child_message_at(store, generation, 2_000)
        await store.ingest(fence_support._unknown_turn("newer-turn"), generation)
        child = await store.session_projection("child")
        assert child is not None, "The seeded child must remain present."
        fence = projection_enrichment_fence(child)
        revision = projection_message_revision(child)
        assert fence > basis, "The fixture needs a private execution fence."
        assert revision > 0, "The fixture needs a changed message revision."
        enricher = CollectorEnricher(store, "leynos")
        enricher.replace_catalogue([
            RawSession(id="root"),
            RawSession(id="child", parent_session_id="root", last_message_at=2_000),
        ])
        activity = mock.AsyncMock(return_value=None)
        show = mock.AsyncMock(return_value=None)
        await enricher.enrich_once(
            generation, readers=InjectedReaderPorts(activity, show)
        )

    received = {
        "activity": _child_reader_args(activity),
        "show": _child_reader_args(show),
    }
    expected = {
        "activity": ("child", basis, fence),
        "show": (
            "child",
            basis,
            ShowReadEvidence(
                message_at=2_000,
                enrichment_fence=fence,
                message_revision=revision,
            ),
        ),
    }
    assert received[reader_kind] == expected[reader_kind], (
        "The injected reader must receive captured execution and message evidence."
    )
