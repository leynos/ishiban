"""Resolve board access by public session identity without reading providers."""

import dataclasses as dc
import typing as typ

from ishiban.board_navigation import BoundSession, UnboundOwner, session_access
from ishiban.domain import StorageUnavailableError
from ishiban.session_identity import public_slug

if typ.TYPE_CHECKING:
    from ishiban.board_navigation import BoardSources, Linkability
    from ishiban.session_registry import SessionRegistry

type SessionAccess = dict[str, BoundSession | UnboundOwner]


@dc.dataclass(frozen=True, slots=True)
class BoardResult:
    """Keep session access keyed by public identity alongside the web selector."""

    workspace_slug: str | None
    access: SessionAccess


@dc.dataclass(frozen=True, slots=True)
class BoardQueries:
    """Resolve capabilities from each immutable owner, independent of its phase."""

    workspace_id: str
    registry: SessionRegistry
    sources: BoardSources
    is_linkable: Linkability

    async def snapshot(self, session_ids: set[str]) -> BoardResult:
        """Resolve the board's public selector and access in one batch.

        Returns
        -------
        BoardResult
            For example, an invalid selector leaves the workspace slug absent.

        Raises
        ------
        StorageUnavailableError
            If snapshot owners cannot be read.
        """
        try:
            access = await self.sessions(session_ids)
        except StorageUnavailableError as error:
            error.add_note("operation=board.snapshot")
            raise
        return BoardResult(public_slug(self.sources.workspace_slug), access)

    async def sessions(self, session_ids: set[str]) -> SessionAccess:
        """Resolve one batch of public session identities.

        Returns
        -------
        SessionAccess
            For example, two identical external IDs retain distinct public keys.

        Raises
        ------
        StorageUnavailableError
            If any owner batch fails.

        Notes
        -----
        Only missing owners appear unbound. No partial batch is returned.
        """
        try:
            owners = await self.registry.owners(session_ids)
        except StorageUnavailableError as error:
            error.add_note("operation=board.sessions")
            raise
        return {
            key: session_access(
                owners.get(key), self.workspace_id, self.sources, self.is_linkable
            )
            for key in session_ids
        }
