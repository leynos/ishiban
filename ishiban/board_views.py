"""Project the same public session, export and replay views for each client."""

import datetime as dt
import typing as typ

import msgspec

from ishiban.dashboard_dump import build_dashboard_dump
from ishiban.health_projection import board_health
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    from ishiban.board_presentation import BoardPresentation
    from ishiban.detail_pagination import TurnPageCursor
    from ishiban.storage import Store


class ReplayUnavailableError(StorageUnavailableError):
    """Retain only the affected batch size for safe diagnostics."""

    def __init__(self, size: int) -> None:
        """Record how many views could not be resolved."""
        super().__init__()
        self.size = size


async def replay(
    store: Store, board: BoardPresentation, cursor: int
) -> list[dict[str, object]]:
    """Overlay current public projections on up to 100 journal rows.

    Returns
    -------
    list
        For example, collector rows expose board health.

    Raises
    ------
    ReplayUnavailableError
        When ownership cannot be resolved.
    """
    rows = await store.events(cursor, limit=100)
    session_rows = [row for row in rows if "sessionId" in row]
    projections = [
        msgspec.convert(row["projection"], type=dict[str, object])
        for row in session_rows
    ]
    views = await store.restore_activity(projections)
    try:
        public = await board.sessions(views)
    except StorageUnavailableError:
        raise ReplayUnavailableError(len(views)) from None
    for row, view in zip(session_rows, public, strict=True):
        row["projection"] = view
    for row in rows:
        if row["source"] == "collector":
            row["projection"] = board_health(
                typ.cast("dict[str, object]", row["projection"])
            )
    return rows


async def session_detail(
    store: Store,
    board: BoardPresentation,
    session_id: str,
    after: TurnPageCursor | None,
) -> dict[str, object] | None:
    """Restore visible activity and ownership for a selected page.

    Returns
    -------
    dict or None
        For example, an unknown session has no page.
    """
    detail = await store.detail(session_id, after)
    if detail is not None:
        projection = msgspec.convert(detail["session"], type=dict[str, object])
        restored = (await store.restore_activity([projection]))[0]
        detail["session"] = (await board.sessions([restored]))[0]
    return detail


def dashboard_export(
    store: Store, snapshot: dict[str, object], annotations: dict[str, dict[str, object]]
) -> dict[str, object]:
    """Stamp a public dashboard export with the workspace clock.

    Returns
    -------
    dict
        The dashboard including separately read annotations.
    """
    generated_at = (
        dt.datetime
        .fromtimestamp(store.wall_clock(), dt.UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    return build_dashboard_dump(
        snapshot,
        annotations,
        generated_at=generated_at,
        workspace_slug=typ.cast("str | None", snapshot.get("workspaceSlug")),
    )
