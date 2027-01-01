"""Exercise catalogue publication outcomes without the refresh scheduler."""

import dataclasses as dc
import typing as typ
from unittest import mock

import pytest
from storage_support import opened_store
from test_source_supervision import _Source

from ishiban.collector import Collector
from ishiban.collector_health import (
    ENRICHMENT_WARNING,
    ReconciliationOutcome,
    SourceHealth,
    catalogue_warning,
)
from ishiban.collector_wiring import CollectorOptions, bind_observer
from ishiban.observer_diagnostics import ObserverKind
from ishiban.source_workers import reconcile_catalogue

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("page_flags", "failure", "expected", "warning"),
    [
        ((True, False), None, ReconciliationOutcome.COMPLETE, None),
        (
            (True, True),
            None,
            ReconciliationOutcome.CACHED,
            "Offline catalogue verified against an earlier online check.",
        ),
        (
            (True, True),
            ENRICHMENT_WARNING,
            ReconciliationOutcome.ENRICHMENT_FAILED,
            ENRICHMENT_WARNING,
        ),
        (
            (False, True),
            None,
            ReconciliationOutcome.INCOMPLETE,
            "Catalogue incomplete; associations may be stale.",
        ),
        (
            (True, False),
            ENRICHMENT_WARNING,
            ReconciliationOutcome.ENRICHMENT_FAILED,
            ENRICHMENT_WARNING,
        ),
        (
            (False, False),
            ENRICHMENT_WARNING,
            ReconciliationOutcome.INCOMPLETE,
            "Catalogue incomplete; associations may be stale.",
        ),
    ],
)
async def test_reconciliation_reports_only_current_page(
    *,
    page_flags: tuple[bool, bool],
    failure: str | None,
    expected: ReconciliationOutcome,
    warning: str | None,
) -> None:
    """Report incompleteness before enrichment failures and cached evidence."""
    complete, is_cached = page_flags
    page = dc.replace(
        await _Source("local").discover(), complete=complete, is_cached=is_cached
    )
    worker = mock.Mock(reconcile=mock.AsyncMock(), read_background=None)
    worker.enrichment.enrichment_error = failure
    outcome = await reconcile_catalogue(worker, page)
    assert outcome is expected, "Classify the page independently of presentation."
    assert catalogue_warning(outcome) == warning, "Preserve operator diagnostics."
    worker.reconcile.assert_awaited_once_with(page, background_tasks=None)
    worker.load_background.assert_not_called()
    worker.ports.catalogue.discover.assert_not_called()


@pytest.mark.asyncio
async def test_refused_page_does_not_change_the_discovery_result() -> None:
    """Downgrading a refused poll must preserve the original discovery result."""
    page = await _Source("local").discover()
    partial = SourceHealth.blocked_by("refused").publication_page(page)
    assert not partial.complete, "Treat a refused observer's catalogue as partial."
    assert page.complete, "Keep discovery evidence intact."
    assert SourceHealth().publication_page(partial) is partial, (
        "Never upgrade partial discovery."
    )


@pytest.mark.asyncio
async def test_bind_observer_matches_reader_ownership_to_the_ports(
    tmp_path: Path,
) -> None:
    """Compose the injected and executable observers without starting either."""
    ports = _Source("remote").ports()
    injected = bind_observer(CollectorOptions(source_ports=ports), "remote")
    assert injected.kind is ObserverKind.INJECTED, "The primary can use injected ports."
    assert injected.ports is ports, "Keep the injected observer."
    assert not injected.has_targeted_reads, "A catalogue port has no implicit readers."
    default = bind_observer(CollectorOptions(auxiliary_tasks=False), "remote")
    assert default.kind is ObserverKind.LODY, "Reader opt-out preserves adapter kind."
    assert not default.has_targeted_reads, "Respect the auxiliary opt-out."
    async with opened_store(tmp_path) as store:
        imported = Collector.primary(
            store, "remote", CollectorOptions(source_ports=ports)
        )
        assert not imported.polls.routes.has_lody, "Stale repair requires Lody."
        lody = Collector.primary(
            store, "remote", CollectorOptions(auxiliary_tasks=False)
        )
        assert lody.polls.routes.has_lody, "The Lody adapter supports stale repair."
