"""Capture a secondary provider's generation before collector reads.

ProviderSweep.persist_background delegates the transactional generation
check to SourceJournal so a late probe cannot overwrite a newer connection.
"""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.projection_evidence import is_present_projection

if typ.TYPE_CHECKING:
    from ishiban.domain import NativeCommit, NativeUpdate
    from ishiban.session_reads import SessionReads
    from ishiban.storage.source_journal import SourceJournal


@dc.dataclass(frozen=True, slots=True)
class ProviderSweep:
    """Retain the same provider, projection and generation through publication."""

    reads: SessionReads
    journal: SourceJournal
    generation: int
    projection: dict[str, object]

    async def persist_background(
        self, update: NativeUpdate
    ) -> NativeCommit | typ.Literal[False]:
        """Commit background membership only under the captured generation.

        Returns
        -------
        NativeCommit or False
            For example, reject a status observed before a reconnect.
        """
        if update.entry.session_id != self.projection.get("sessionId"):
            return False
        result = await storage_call(
            self.journal.native_provenance(update, self.generation)
        )
        return result if result is not None else False


async def provider_sweep(
    reads: SessionReads | None, session_id: str
) -> ProviderSweep | None:
    """Bind a secondary source without consulting a default adapter.

    Returns
    -------
    ProviderSweep or None
        For example, skip a disconnected provider with no generation.
    """
    if reads is None:
        return None
    owner = await storage_call(reads.store.registry.owner(session_id))
    if owner is None or owner.provider_instance == LEGACY_PROVIDER:
        return None
    if (owner.provider_instance, owner.upstream_workspace) not in reads.providers:
        diagnostics.get_logger(diagnostics.COLLECTOR).debug(
            "operation=provider_sweep category=provider_unavailable "
            f"provider_tag={diagnostics.identity_tag(owner.provider_instance)}"
        )
        return None
    journal = reads.store.journal(
        owner.provider_instance, upstream_workspace=owner.upstream_workspace
    )
    generation = await storage_call(journal.current_generation())
    projection = await storage_call(reads.store.session_projection(session_id))
    if generation is None:
        diagnostics.get_logger(diagnostics.COLLECTOR).debug(
            "operation=provider_sweep category=missing_generation "
            f"provider_tag={diagnostics.identity_tag(owner.provider_instance)}"
        )
        return None
    if not is_present_projection(projection):
        return None
    return ProviderSweep(
        dc.replace(reads, generation=generation), journal, generation, projection
    )
