"""Assemble peer collectors and reconcile one provider's catalogue.

This composition boundary opens a peer journal and requests retained
background facts through the configured loader. The caller supplies refresh
limits and owns cancellation.
"""

import functools
import typing as typ

from ishiban.collector_health import ReconciliationOutcome, SourceHealth
from ishiban.collector_retry import retry_lifecycle_write
from ishiban.collector_wiring import CollectorBinding, CollectorOptions, bind_observer
from ishiban.source_supervision import SourceSupervision, peer_scope

if typ.TYPE_CHECKING:
    from ishiban import collector, observation, source_supervision
    from ishiban.background_tasks import BackgroundTaskLookup


@typ.runtime_checkable
class _OfflineCatalogue(typ.Protocol):
    """Optional local-cache catalogue port used during refusal backoff."""

    async def discover_offline(self) -> observation.CataloguePage:
        """Read only cached catalogue metadata without online sync."""
        ...


def build_worker(
    primary: collector.Collector, source: source_supervision.AdditionalSource
) -> collector.Collector:
    """Give one provider its own loop, caches, generation and diagnostics.

    Returns
    -------
    collector.Collector
        For example, a local provider never receives default CLI readers.
    """
    settings = primary.scope.settings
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
            settings.sleep,
        )

    key = (source.instance, source.upstream_workspace)
    readers = primary.provider_readers.get(key)
    options = CollectorOptions(
        provider_readers={} if readers is None else {key: readers},
        supervision=SourceSupervision(
            read_budget=primary.source_budgets.get(
                source.instance, primary.lody_semaphore
            )
        ),
        live_sweep_sleep=primary.live_sweep_sleep,
        github=settings.github,
        github_transport=primary.github_transport,
        sleep=settings.sleep,
        source_ports=source.build(checkpoint),
        auxiliary_tasks=primary.auxiliary_tasks,
    )
    scope = peer_scope(journal, source, primary.scope)
    observer = bind_observer(options, source.upstream_workspace)
    return type(primary)(
        primary.store,
        scope,
        CollectorBinding(source.upstream_workspace, options, observer),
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
    health: SourceHealth,
) -> ReconciliationOutcome:
    """Keep a refused source on catalogue-only polling until the next ready.

    Discovery and reconciliation errors propagate to the refresh policy.
    Storage failures retain the collector's separate retry path.

    Returns
    -------
    ReconciliationOutcome
        For example, an incomplete page reports INCOMPLETE.
    """
    if worker.scope.is_primary and not worker.background_tasks.is_hydrated:
        worker.background_tasks.hydrate_from_sources(await worker.load_background())
    if initial is not None:
        page = initial
    elif health.blocked is not None:
        catalogue = worker.ports.catalogue
        if not isinstance(catalogue, _OfflineCatalogue):
            # Never fall back to an online catalogue read during refusal backoff.
            return ReconciliationOutcome.INCOMPLETE
        page = await catalogue.discover_offline()
    else:
        page = await worker.ports.catalogue.discover()
    page.require_workspace(worker.scope.workspace_id)
    return await reconcile_catalogue(worker, health.publication_page(page))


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
