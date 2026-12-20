"""Publish reconciled catalogue entries before exposing a sweep revision.

Combine the collector's primary catalogue with peer entries from the
``SessionReads`` registry. Load those entries under the publication lock
owned by ``LiveBackgroundSweeper`` and notify readers after the writes.
"""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.collector_defaults import log_cache_outcomes
from ishiban.domain import CatalogueEntry, uses_default_branch_fallback
from ishiban.live_background_probe import idle_catalogue_rows
from ishiban.observation import DiscoveredSession
from ishiban.storage.collector_boundary import storage_call

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.activity_enrichment import CollectorEnricher
    from ishiban.background_state import BackgroundTaskLookup
    from ishiban.default_branch_cache import DefaultBranchCache
    from ishiban.observation import CataloguePage
    from ishiban.primary_pr import PersistedCatalogueFacts
    from ishiban.session_reads import SessionReads
    from ishiban.stale_active_reconciler import StaleActiveReconciler

LOGGER = diagnostics.get_logger("ishiban.collector")


@dc.dataclass(frozen=True, slots=True)
class CataloguePublication:
    """Bind one catalogue to its resolved entries and guarded store writer."""

    catalogue: CataloguePage
    load_facts: cabc.Callable[
        [], cabc.Awaitable[cabc.Mapping[str, PersistedCatalogueFacts | None]]
    ]
    resolve_entry: cabc.Callable[
        [
            DiscoveredSession,
            PersistedCatalogueFacts | None,
            BackgroundTaskLookup | None,
        ],
        CatalogueEntry,
    ]
    write_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]]
    on_interrupted: cabc.Callable[[list[DiscoveredSession]], None]
    proposed: BackgroundTaskLookup | None = None

    async def publish(self) -> dict[str, CatalogueEntry]:
        """Commit all entries and return the matching sweep snapshot.

        Returns
        -------
        dict[str, CatalogueEntry]
            Entries accepted for the same reconciled catalogue revision.
        """
        facts = await self.load_facts()
        entries: dict[str, CatalogueEntry] = {}
        try:
            for session in self.catalogue.sessions:
                resolved = self.resolve_entry(
                    session, facts.get(session.id), self.proposed
                )
                await storage_call(self.write_entry(resolved))
                entries[session.id] = resolved
        except BaseException:
            # A failed or cancelled complete page can also leave durable rows.
            # Fence just that prefix before releasing the publication lock.
            if entries:
                self.on_interrupted(self.catalogue.sessions[: len(entries)])
            raise
        if uses_default_branch_fallback(entries.values()):
            LOGGER.warning("PR target default branch unavailable category=fallback")
        return entries


@dc.dataclass(frozen=True, slots=True)
class SweepPublication:
    """Combine reader candidates without writing peer entries as legacy rows."""

    publication: CataloguePublication
    peers: list[CatalogueEntry]

    def notify(
        self,
        stale: StaleActiveReconciler,
        activity: CollectorEnricher,
        defaults: DefaultBranchCache,
    ) -> None:
        """Wake readers after publication, reserving stale repair for primary IDs."""
        stale.note_catalogue(idle_catalogue_rows(self.publication.catalogue.sessions))
        activity.replace_catalogue(self.sessions)
        log_cache_outcomes(defaults, logger=LOGGER)

    @property
    def sessions(self) -> list[DiscoveredSession]:
        """Build sweep inputs from the primary page and retained peer entries.

        Returns
        -------
        list[DiscoveredSession]
            For example, peer parent and child IDs are both public keys.
        """
        return [
            *self.publication.catalogue.sessions,
            *(
                DiscoveredSession(
                    id=entry.session_id,
                    is_archived=entry.archived,
                    parent_session_id=entry.parent_session_id,
                    last_message_at=entry.last_message_at,
                    created_at=entry.created_at,
                )
                for entry in self.peers
            ),
        ]

    async def publish_members(self) -> dict[str, CatalogueEntry]:
        """Keep native status candidates paired with the original metadata.

        Returns
        -------
        dict[str, CatalogueEntry]
            For example, secondary rows never enter the primary journal writer.
        """
        entries = await self.publication.publish()
        entries.update((entry.session_id, entry) for entry in self.peers)
        return entries


async def sweep_publication(
    publication: CataloguePublication, reads: SessionReads | None
) -> SweepPublication:
    """Load secondary sweep membership under the native publication lock.

    Returns
    -------
    SweepPublication
        For example, an unconfigured collector skips the secondary query.
    """
    peers = []
    if reads is not None and reads.providers:
        peers = await storage_call(
            reads.store.registry.sweep_entries(frozenset(reads.providers))
        )
    return SweepPublication(publication, peers)
