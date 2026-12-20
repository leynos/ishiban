"""Publish reconciled catalogue entries before exposing a sweep revision.

``ishiban.collector`` supplies resolved entries and a store writer. The
``LiveBackgroundSweeper`` sees them only after all writes complete under its
private publication lock.
"""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.domain import CatalogueEntry, uses_default_branch_fallback
from ishiban.storage.collector_boundary import storage_call

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.observation import CataloguePage, DiscoveredSession
    from ishiban.primary_pr import PersistedCatalogueFacts

LOGGER = diagnostics.get_logger("ishiban.collector")


@dc.dataclass(frozen=True, slots=True)
class CataloguePublication:
    """Bind one catalogue to its resolved entries and guarded store writer."""

    catalogue: CataloguePage
    facts: cabc.Mapping[str, PersistedCatalogueFacts | None]
    resolve_entry: cabc.Callable[
        [DiscoveredSession, PersistedCatalogueFacts | None], CatalogueEntry
    ]
    write_entry: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]]
    on_partial: cabc.Callable[[list[DiscoveredSession]], None]

    async def publish(self) -> dict[str, CatalogueEntry]:
        """Commit all entries and return the matching sweep snapshot.

        Returns
        -------
        dict[str, CatalogueEntry]
            Entries accepted for the same reconciled catalogue revision.
        """
        entries: dict[str, CatalogueEntry] = {}
        try:
            for session in self.catalogue.sessions:
                resolved = self.resolve_entry(session, self.facts.get(session.id))
                await storage_call(self.write_entry(resolved))
                entries[session.id] = resolved
        finally:
            # Validated pages have unique IDs. A failed later row must not
            # strand the committed prefix behind an old message fence.
            is_partial = not self.catalogue.complete or len(entries) < len(
                self.catalogue.sessions
            )
            if entries and is_partial:
                self.on_partial(self.catalogue.sessions[: len(entries)])
        if uses_default_branch_fallback(entries.values()):
            LOGGER.warning("PR target default branch unavailable category=fallback")
        return entries
