"""Compose public board facts without consulting providers or changing evidence."""

import dataclasses as dc
import typing as typ

from ishiban.board_navigation import session_access
from ishiban.domain import StorageUnavailableError
from ishiban.health_projection import board_health
from ishiban.public_projection import public_board_session
from ishiban.session_identity import public_slug

if typ.TYPE_CHECKING:
    from ishiban.board_navigation import BoardSources
    from ishiban.session_registry import SessionRegistry

type View = dict[str, object]


@dc.dataclass(frozen=True, slots=True)
class BoardQueries:
    """Project capabilities from each immutable owner, independent of its phase."""

    workspace_id: str
    registry: SessionRegistry
    sources: BoardSources

    async def snapshot(self, snapshot: View) -> View:
        """Shape a single activity snapshot for the browser and dashboard export.

        Returns
        -------
        View
            For example, both surfaces publish the same sanitized diagnostics.

        Raises
        ------
        StorageUnavailableError
            If snapshot owners cannot be read.

        Notes
        -----
        Failure leaves the supplied snapshot unchanged.
        """
        try:
            sessions = await self.sessions(typ.cast("list[View]", snapshot["sessions"]))
        except StorageUnavailableError as error:
            error.add_note("operation=board.snapshot")
            raise
        result = {
            **snapshot,
            "sessions": sessions,
            "collector": board_health(typ.cast("View", snapshot["collector"])),
        }
        if slug := public_slug(self.sources.workspace_slug):
            result["workspaceSlug"] = slug
        return result

    async def sessions(self, projections: list[View]) -> list[View]:
        """Resolve one batch of public session projections.

        Returns
        -------
        list[View]
            For example, two identical external IDs retain distinct public keys.

        Raises
        ------
        StorageUnavailableError
            If any owner batch fails.

        Notes
        -----
        Only missing owners appear unbound. No partial batch is returned.
        """
        session_ids = {str(row["sessionId"]) for row in projections}
        try:
            owners = await self.registry.owners(session_ids)
        except StorageUnavailableError as error:
            error.add_note("operation=board.sessions")
            raise
        return [
            public_board_session(
                row,
                session_access(
                    owners.get(str(row["sessionId"])), self.workspace_id, self.sources
                ),
            )
            for row in projections
        ]
