"""Apply typed access decisions to ordered snapshot and replay projections.

Public session IDs may recur in a replay batch. Resolve each identity once
while preserving every row and its original position on the wire.
"""

import dataclasses as dc
import typing as typ

from ishiban.health_projection import board_health
from ishiban.public_projection import public_board_session

if typ.TYPE_CHECKING:
    from ishiban.board_queries import BoardQueries, SessionAccess

type View = dict[str, object]


def _identities(rows: list[View]) -> set[str]:
    """Select the public identities used by the registry.

    Returns
    -------
    set[str]
        For example, two revisions of a single session yield one key.
    """
    return {str(row["sessionId"]) for row in rows}


def _render(rows: list[View], access: SessionAccess) -> list[View]:
    """Apply each decision without mutating a stored projection.

    Returns
    -------
    list[View]
        For example, repeated revisions keep their individual evidence.
    """
    return [public_board_session(row, access[str(row["sessionId"])]) for row in rows]


@dc.dataclass(frozen=True, slots=True)
class BoardPresentation:
    """Adapt stored projections for the API and the dashboard export."""

    queries: BoardQueries

    async def snapshot(self, snapshot: View) -> View:
        """Publish a complete snapshot after resolving all owners.

        Returns
        -------
        View
            For example, a board with no web workspace omits the optional slug.

        Notes
        -----
        StorageUnavailableError propagates without modifying the input.
        """
        rows = typ.cast("list[View]", snapshot["sessions"])
        result = await self.queries.snapshot(_identities(rows))
        public = {
            **snapshot,
            "sessions": _render(rows, result.access),
            "collector": board_health(typ.cast("View", snapshot["collector"])),
        }
        if result.workspace_slug:
            public["workspaceSlug"] = result.workspace_slug
        return public

    async def sessions(self, projections: list[View]) -> list[View]:
        """Publish ordered detail or replay rows after a single lookup.

        Returns
        -------
        list[View]
            For example, an absent owner yields a session without actions.

        Notes
        -----
        StorageUnavailableError propagates without returning partial results.
        """
        access = await self.queries.sessions(_identities(projections))
        return _render(projections, access)
