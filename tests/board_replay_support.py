"""Compose test replay with the standard primary and no optional peer readers."""

import typing as typ

from ishiban.api import EventsResource
from ishiban.api_readers import ApiReaders
from ishiban.board_presentation import BoardPresentation
from ishiban.board_queries import BoardQueries
from ishiban.lody_links import is_native_linkable

if typ.TYPE_CHECKING:
    from ishiban.storage import Store
    from ishiban.task_annotations_api import AnnotationStream


def replay_events(
    store: Store, annotations: AnnotationStream | None = None
) -> EventsResource:
    """Build a stream for tests that need no explicit provider configuration.

    Returns
    -------
    EventsResource
        For example, a heartbeat test can use this with an empty journal.
        Tests of peer actions must supply their own board to EventsResource.
    """
    board = BoardPresentation(
        BoardQueries(
            store.workspace_id, store.registry, ApiReaders(), is_native_linkable
        )
    )
    return EventsResource(store, annotations, board=board)
