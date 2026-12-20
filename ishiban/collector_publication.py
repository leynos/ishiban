"""Publish reconciled catalogue entries before exposing a sweep revision.

Combine the collector's primary catalogue with peer entries from the
``SessionReads`` registry. Load those entries under the publication lock
owned by ``LiveBackgroundSweeper``. The collector notifies readers after commit.
"""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.domain import CatalogueEntry, uses_default_branch_fallback
from ishiban.observation import DiscoveredSession
from ishiban.storage.collector_boundary import storage_call

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import (
        activity_enrichment,
        live_background_probe,
        stale_active_reconciler,
    )
    from ishiban.background_state import BackgroundTaskLookup
    from ishiban.observation import CataloguePage
    from ishiban.primary_pr import PersistedCatalogueFacts
    from ishiban.session_reads import SessionReads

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
        peers = await reads.queries.sweep_entries(frozenset(reads.providers))
    return SweepPublication(publication, peers)


async def publish_partial(
    publication: CataloguePublication,
    live: live_background_probe.LiveBackgroundSweeper,
    stale: stale_active_reconciler.StaleActiveReconciler,
    enrichment: activity_enrichment.CollectorEnricher,
) -> None:
    """Fence touched rows before writing, preserving omitted sweep members."""
    sessions = publication.catalogue.sessions
    LOGGER.warning(
        "operation=catalogue.publish_partial "
        f"session_count={len(sessions)} incomplete=true"
    )
    if not sessions:
        return
    touched = frozenset(row.id for row in sessions)
    async with live.publication_scope():
        live.exclude_partial(touched)
        stale.invalidate_sessions(touched)
        await publication.publish()
        enrichment.note_partial_catalogue(sessions)
