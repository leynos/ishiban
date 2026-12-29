"""Compose two inbound adapters around one worker's application services."""

import typing as typ

from falcon import asgi

from ishiban.mcp_board import BoardTools
from ishiban.mcp_commands import composer_tools
from ishiban.mcp_families import family_tool
from ishiban.mcp_transport import LocalMcp
from ishiban.mcp_unlocks import UNLOCKS

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from starlette.types import ASGIApp

    from ishiban.board_presentation import BoardPresentation
    from ishiban.mcp_contract import Tool
    from ishiban.storage import Store
    from ishiban.task_annotations_api import AnnotationStream


class WorkspaceApp(asgi.App):
    """Keep local protocol bindings beside the UI at the composition root."""

    catalogue: cabc.Callable[[], list[Tool]]
    clock: cabc.Callable[[], cabc.Awaitable[tuple[int, int]]]

    def bind_protocol(
        self,
        store: Store,
        board: BoardPresentation,
        annotations: AnnotationStream,
        operations: list[Tool],
    ) -> None:
        """Give each client its own display state and shared application services."""

        async def clock() -> tuple[int, int]:
            """Read committed local clocks without running any collector.

            Returns
            -------
            tuple
                Journal cursor and annotation revision.
            """
            return (
                await store.current_cursor(),
                await store.annotations.current_revision(),
            )

        self.clock = clock

        def catalogue() -> list[Tool]:
            """Create private display state for a new session.

            Returns
            -------
            list
                The complete set of supported operations.
            """
            views = BoardTools(
                store, board, annotations.coordinator, annotations.broadcaster
            )
            return [
                UNLOCKS,
                family_tool(views.public),
                *operations,
                *views.tools(),
                *composer_tools(views.public),
            ]

        self.catalogue = catalogue

    def with_mcp(self) -> LocalMcp:
        """Serve the protocol alongside all existing Falcon routes.

        Returns
        -------
        LocalMcp
            The single ASGI application passed to Uvicorn.
        """
        # Uvicorn supplies concrete dict scopes as required by Falcon.
        return LocalMcp(typ.cast("ASGIApp", self), self.catalogue, self.clock)
