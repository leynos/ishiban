"""Capture a secondary provider's generation before collector reads.

ProviderSweep.persist_background accepts the publication command separately.
The captured read scope never exposes a writable journal.
"""

import dataclasses as dc
import typing as typ

from ishiban import diagnostics
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef
from ishiban.storage.session_queries import projection_row

if typ.TYPE_CHECKING:
    from ishiban.domain import NativeCommit, NativeUpdate
    from ishiban.session_read_ports import PublishNative
    from ishiban.session_reads import SessionReads


@dc.dataclass(frozen=True, slots=True)
class ProviderSweep:
    """Retain the same provider, projection and generation through publication."""

    reads: SessionReads
    owner: ExternalSessionRef
    generation: int
    projection: dict[str, object]

    async def persist_background(
        self, update: NativeUpdate, *, publish: PublishNative
    ) -> NativeCommit | typ.Literal[False]:
        """Commit background membership only under the captured generation.

        Returns
        -------
        NativeCommit or False
            For example, reject a status observed before a reconnect.
        """
        if update.entry.session_id != self.projection.get("sessionId"):
            return False
        result = await publish(self.owner, update, self.generation)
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
    owner = await reads.queries.owner(session_id)
    if owner is None or owner.provider_instance == LEGACY_PROVIDER:
        return None
    if (owner.provider_instance, owner.upstream_workspace) not in reads.providers:
        diagnostics.get_logger(diagnostics.COLLECTOR).debug(
            "operation=provider_sweep category=provider_unavailable "
            f"provider_tag={diagnostics.identity_tag(owner.provider_instance)}"
        )
        return None
    generation = await reads.queries.generation(owner)
    projection = await reads.queries.projection(session_id)
    if generation is None:
        diagnostics.get_logger(diagnostics.COLLECTOR).debug(
            "operation=provider_sweep category=missing_generation "
            f"provider_tag={diagnostics.identity_tag(owner.provider_instance)}"
        )
        return None
    if projection is None or projection.removed:
        return None
    return ProviderSweep(
        dc.replace(reads, generation=generation),
        owner,
        generation,
        projection_row(projection),
    )
