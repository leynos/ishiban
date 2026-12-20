"""Capture and compare execution evidence across an asynchronous owner read.

Each fence pins one connection and one set of private projection revisions.
Only metadata reads depend on message revisions. A provider sweep can pin the
generation earlier, before selecting a particular operation.
"""

import dataclasses as dc
import typing as typ

from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.projection_evidence import (
    projection_enrichment_fence,
    projection_message_revision,
)

if typ.TYPE_CHECKING:
    from ishiban.session_read_ports import SessionQueries
    from ishiban.session_registry import ExternalSessionRef


def basis(projection: dict[str, object]) -> int:
    """Extract the execution revision.

    Returns
    -------
    int
        For example, an initial catalogue row has revision zero.
    """
    return int(str(projection.get("lastActivityEventId") or 0))


def _cache_prefix(owner: ExternalSessionRef, generation: int) -> int:
    """Keep first-generation CLI keys compatible while fencing reconnects.

    Returns
    -------
    int
        For example, reconnecting changes the high word even for unchanged sessions.
    """
    if owner.provider_instance == LEGACY_PROVIDER and generation == 1:
        return 0
    return generation << 64


def _cache_revision(row: dict[str, object], *, show: bool) -> int:
    """Give two-argument readers a private cache revision.

    Returns
    -------
    int
        For example, after the first message change, show readers use the
        local event ID so a timestamp returning to its prior value cannot
        revive cached history. Activity ignores message-only refreshes.
    """
    if show and projection_message_revision(row):
        return int(str(row["lastEventId"]))
    return projection_enrichment_fence(row)


def _evidence(row: dict[str, object], *, show: bool) -> tuple[int, int, int]:
    """Select the revisions that can supersede one response.

    Returns
    -------
    tuple[int, int, int]
        For example, only metadata reads depend on message time changes.
    """
    return (
        basis(row),
        projection_enrichment_fence(row),
        projection_message_revision(row) if show else 0,
    )


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ReadFence:
    """Keep immutable evidence for one owner and one operation."""

    owner: ExternalSessionRef
    session_id: str
    generation: int
    revision: int
    evidence: tuple[int, int, int]
    show: bool

    async def stale_reason(
        self, queries: SessionQueries
    ) -> typ.Literal["generation", "evidence"] | None:
        """Check the generation after fetching the current projection.

        Returns
        -------
        str or None
            For example, a reconnect supersedes even an unchanged projection.
        """
        current = await queries.projection(self.session_id)
        if await queries.generation(self.owner) != self.generation:
            return "generation"
        if current is None or current.basis is None:
            return "evidence"
        actual = (
            current.basis.activity_event_id,
            current.basis.enrichment_fence_id,
            current.message_revision if self.show else 0,
        )
        if actual != self.evidence:
            return "evidence"
        return None


def capture_fence(
    owner: ExternalSessionRef,
    projection: dict[str, object],
    *,
    generation: int,
    show: bool,
) -> ReadFence:
    """Capture the execution evidence and cache revision for a generation.

    Returns
    -------
    ReadFence
        For example, a sweep pins each result to its admitted generation.
    """
    return ReadFence(
        owner=owner,
        session_id=str(projection["sessionId"]),
        generation=generation,
        revision=_cache_prefix(owner, generation)
        | _cache_revision(projection, show=show),
        evidence=_evidence(projection, show=show),
        show=show,
    )
