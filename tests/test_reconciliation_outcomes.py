"""Exercise catalogue publication outcomes without the refresh scheduler."""

import dataclasses as dc
from unittest import mock

import pytest
from test_source_supervision import _Source

from ishiban.collector_enrichment import ENRICHMENT_WARNING
from ishiban.collector_retry import (
    ReconciliationOutcome,
    SourceHealth,
    catalogue_warning,
)
from ishiban.collector_wiring import CollectorOptions, bind_observer
from ishiban.observer_diagnostics import ObserverKind
from ishiban.source_workers import reconcile_catalogue


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("complete", "failure", "expected", "warning"),
    [
        (True, None, ReconciliationOutcome.COMPLETE, None),
        (
            True,
            ENRICHMENT_WARNING,
            ReconciliationOutcome.ENRICHMENT_FAILED,
            ENRICHMENT_WARNING,
        ),
        (
            False,
            ENRICHMENT_WARNING,
            ReconciliationOutcome.INCOMPLETE,
            "Catalogue incomplete; associations may be stale.",
        ),
    ],
)
async def test_reconciliation_reports_only_current_page(
    *,
    complete: bool,
    failure: str | None,
    expected: ReconciliationOutcome,
    warning: str | None,
) -> None:
    """An incomplete page takes priority over retained enrichment failures."""
    page = dc.replace(await _Source("local").discover(), complete=complete)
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


def test_bind_observer_matches_reader_ownership_to_the_ports() -> None:
    """Compose the injected and executable observers without starting either."""
    ports = _Source("remote").ports()
    injected = bind_observer(CollectorOptions(source_ports=ports), "remote")
    assert injected.kind is ObserverKind.INJECTED, "The primary can use injected ports."
    assert injected.ports is ports, "Keep the injected observer."
    assert not injected.has_targeted_reads, "A catalogue port has no implicit readers."
    assert not injected.repair_stale_activity, "Stale repair requires Lody."
    default = bind_observer(CollectorOptions(auxiliary_tasks=False), "remote")
    assert default.kind is ObserverKind.LODY, "Reader opt-out preserves adapter kind."
    assert not default.has_targeted_reads, "Respect the auxiliary opt-out."
    assert default.repair_stale_activity, "The Lody adapter supports stale repair."
