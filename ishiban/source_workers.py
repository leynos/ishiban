"""Assemble peer collectors and reconcile one provider's catalogue.

This composition boundary opens a peer journal and requests retained
background facts through the configured loader. The caller supplies refresh
limits and owns cancellation.
"""

import asyncio
import functools
import typing as typ

from ishiban.collector_retry import (
    ReconciliationOutcome,
    catalogue_warning,
    retry_lifecycle_write,
)
from ishiban.collector_wiring import CollectorOptions, bind_observer
from ishiban.source_supervision import SourceSupervision, peer_scope

if typ.TYPE_CHECKING:
    from ishiban import collector, collector_retry, observation, source_supervision
    from ishiban.background_tasks import BackgroundTaskLookup


def build_worker(
    primary: collector.Collector, source: source_supervision.AdditionalSource
) -> collector.Collector:
    """Give one provider its own loop, caches, generation and diagnostics.

    Returns
    -------
    collector.Collector
        For example, a local provider never receives default CLI readers.
    """
    settings = primary.scope.options
    journal = primary.store.journal(
        source.instance, upstream_workspace=source.upstream_workspace
    )

    async def checkpoint(stream: str) -> int | None:
        """Retry only the affected source when resume storage is busy.

        Returns
        -------
        int or None
            For example, a previously unseen stream has no resume position.
        """
        return await retry_lifecycle_write(
            "checkpoint",
            functools.partial(journal.checkpoint, stream),
            settings.sleep or asyncio.sleep,
        )

    key = (source.instance, source.upstream_workspace)
    readers = settings.provider_readers.get(key)
    options = CollectorOptions(
        provider_readers={} if readers is None else {key: readers},
        supervision=SourceSupervision(
            read_budget=primary.source_budgets.get(
                source.instance, primary.lody_semaphore
            )
        ),
        live_sweep_sleep=settings.live_sweep_sleep,
        github=settings.github,
        github_transport=settings.github_transport,
        sleep=settings.sleep,
        source_ports=source.build(checkpoint),
        auxiliary_tasks=settings.auxiliary_tasks,
    )
    scope = peer_scope(journal, source, options, primary.scope)
    observer = bind_observer(options, source.upstream_workspace)
    return type(primary)(
        primary.store, source.upstream_workspace, scope=scope, observer=observer
    )


async def _background(
    worker: collector.Collector, page: observation.CataloguePage
) -> BackgroundTaskLookup | None:
    """Limit native probes to complete, non-empty Lody catalogues.

    Returns
    -------
    BackgroundTaskLookup or None
        For example, a refused source retains its last-known evidence.
    """
    if worker.read_background is None or not all((page.complete, page.sessions)):
        return None
    return await worker.read_background(
        schedule_scan=worker.background_tasks.schedule_scan,
        known_session_ids=frozenset(session.id for session in page.sessions),
    )


async def refresh_catalogue(
    worker: collector.Collector,
    initial: observation.CataloguePage | None,
    health: collector_retry.SourceHealth,
) -> str | None:
    """Keep a refused source on catalogue-only polling until the next ready.

    Discovery and reconciliation errors propagate to the refresh policy.
    Storage failures retain the collector's separate retry path.

    Returns
    -------
    str or None
        For example, an incomplete page leaves a bounded warning.
    """
    if worker.scope.is_primary and not worker.background_tasks.is_hydrated:
        worker.background_tasks.hydrate_from_sources(await worker.load_background())
    page = initial or await worker.ports.catalogue.discover()
    page.require_workspace(worker.scope.workspace_id)
    outcome = await reconcile_catalogue(worker, health.publication_page(page))
    return catalogue_warning(outcome)


async def reconcile_catalogue(
    worker: collector.Collector, page: observation.CataloguePage
) -> ReconciliationOutcome:
    """Publish a validated page with any eligible background evidence.

    Returns
    -------
    ReconciliationOutcome
        For example, a partial page skips enrichment and cannot report
        a cached warning from an earlier complete catalogue.
    """
    background = await _background(worker, page)
    await worker.reconcile(page, background_tasks=background)
    if not page.complete:
        return ReconciliationOutcome.INCOMPLETE
    if worker.enrichment.enrichment_error is not None:
        return ReconciliationOutcome.ENRICHMENT_FAILED
    return ReconciliationOutcome.COMPLETE
