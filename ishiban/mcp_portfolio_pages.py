"""Page global rankings without repeating provider reads or graph walks."""

import asyncio
import collections
import dataclasses as dc
import secrets
import time
import typing as typ
from http import HTTPStatus

import msgspec

from ishiban.mcp_contract import Frame, ToolError
from ishiban.mcp_portfolio_response import (
    MAX_OUTPUT_BYTES,
    PortfolioResult,
    encoded_result_size,
    result_frame,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.mcp_portfolio_policy import PortfolioRequest

MAX_PAGE_SIZE = 128
CURSOR_LENGTH = 32
_MAX_SNAPSHOT_BYTES = 8 * MAX_OUTPUT_BYTES
_MAX_SNAPSHOTS = 4
_LIFETIME_SECONDS = 300


def page_size(args: Frame) -> int | None:
    """Validate pagination before consulting Studio, including direct callers.

    Returns
    -------
    int or None
        A row ceiling, or None for the original complete response.

    Raises
    ------
    ToolError
        When the requested page is outside the advertised range.
    """
    if "pageSize" not in args:
        return None
    size = args["pageSize"]
    if type(size) is not int or not 1 <= size <= MAX_PAGE_SIZE:
        raise ToolError(HTTPStatus.BAD_REQUEST, "Invalid portfolio page size.")
    return size


@dc.dataclass(frozen=True, slots=True)
class _Page:
    """Store encoded rows so a returned mutable frame cannot change later reads."""

    rows: bytes
    next_cursor: str | None


@dc.dataclass(frozen=True, slots=True)
class _Snapshot:
    """Keep global leaders once even for one-score pages."""

    request: PortfolioRequest
    size: int
    metadata: bytes
    pages: dict[str, _Page]

    def read(self, key: str) -> Frame:
        """Decode a fresh copy of one slice and the common ranking metadata.

        Returns
        -------
        Frame
            One page with global leaders and a nullable next cursor.
        """
        page = self.pages[key]
        frame = msgspec.json.decode(self.metadata, type=Frame)
        scores, unverified = msgspec.json.decode(page.rows)
        frame.update(
            scores=scores, unverifiedTasks=unverified, nextCursor=page.next_cursor
        )
        return frame


def _whole(result: PortfolioResult) -> Frame:
    """Keep the legacy response complete unless the caller opted into pages.

    Returns
    -------
    Frame
        All ranked scores and unverified tasks.

    Raises
    ------
    ToolError
        When a single response would exceed the byte budget.
    """
    if encoded_result_size(result) > MAX_OUTPUT_BYTES:
        raise ToolError(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            "Roadmap portfolio exceeds one MiB. Retry with pageSize.",
        )
    return result_frame(result)


def _metadata(result: PortfolioResult) -> bytes:
    """Encode shared fields with space for the longest continuation.

    Returns
    -------
    bytes
        A response template with empty score and unverified collections.
    """
    empty = dc.replace(result, tasks=[], scored={**result.scored, "scores": {}})
    return msgspec.json.encode({
        **result_frame(empty),
        "nextCursor": "0" * CURSOR_LENGTH,
    })


def _check_snapshot(size: int) -> None:
    """Reject excessive logical output and encoded page storage alike.

    Raises
    ------
    ToolError
        When a ranking exceeds the retained byte budget.
    """
    if size > _MAX_SNAPSHOT_BYTES:
        raise ToolError(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Portfolio snapshot exceeds eight MiB."
        )


def _page_rows(
    result: PortfolioResult, size: int, budget: int
) -> cabc.Iterator[tuple[bytes, bool]]:
    """Split scores and unverified identities at common page boundaries.

    Yields
    ------
    tuple[bytes, bool]
        One encoded pair of slices and whether another slice follows.

    Raises
    ------
    ToolError
        If a task and the global leaders cannot fit on one page.
    """
    scores = list(result.scored["scores"].items())
    unknown = [task.identity for task in result.tasks if task.unverified]
    count = max(len(scores), len(unknown))
    start = 0
    while True:
        end = min(start + size, count)
        # Counting both the tuple delimiters and the template placeholders
        # leaves a few bytes of headroom without re-encoding every leader.
        while True:
            rows = msgspec.json.encode((dict(scores[start:end]), unknown[start:end]))
            if len(rows) <= budget:
                break
            if end - start <= 1:
                raise ToolError(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    "One portfolio item exceeds the page limit.",
                )
            end = start + (end - start) // 2
        yield rows, end < count
        if end == count:
            return
        start = end


def _pack(request: PortfolioRequest, size: int, result: PortfolioResult) -> _Snapshot:
    """Partition one global ranking without splitting a task's impact.

    Returns
    -------
    _Snapshot
        Encoded pages with opaque continuation keys.
    """
    _check_snapshot(encoded_result_size(result, limit=_MAX_SNAPSHOT_BYTES))
    metadata = _metadata(result)
    pages: dict[str, _Page] = {}
    key = ""
    retained = len(metadata)
    for rows, has_more in _page_rows(result, size, MAX_OUTPUT_BYTES - len(metadata)):
        retained += len(rows)
        _check_snapshot(retained)
        following = secrets.token_hex(CURSOR_LENGTH // 2) if has_more else None
        pages[key] = _Page(rows, following)
        if following is not None:
            key = following
    return _Snapshot(request, size, metadata, pages)


class PortfolioPages:
    """Own a short FIFO of recent rankings for one workspace tool instance."""

    def __init__(self, clock: cabc.Callable[[], float] = time.monotonic) -> None:
        """Use a monotonic clock so wall-clock changes cannot extend a cursor."""
        self._clock = clock
        self._recent: collections.deque[tuple[float, _Snapshot]] = collections.deque(
            maxlen=_MAX_SNAPSHOTS
        )

    def _expire(self) -> None:
        """Discard expired rankings lazily without extending their lifetime."""
        now = self._clock()
        while self._recent and self._recent[0][0] <= now:
            self._recent.popleft()

    async def start(
        self, request: PortfolioRequest, size: int | None, result: PortfolioResult
    ) -> Frame:
        """Publish a complete ranking or save a bounded precomputed page set.

        Returns
        -------
        Frame
            The first page, or the original result when pageSize is absent.
        """
        self._expire()
        if size is None:
            return await asyncio.to_thread(_whole, result)
        snapshot = await asyncio.to_thread(_pack, request, size, result)
        if len(snapshot.pages) > 1:
            self._recent.append((self._clock() + _LIFETIME_SECONDS, snapshot))
        return snapshot.read("")

    def resume(
        self, request: PortfolioRequest, size: int | None, cursor: object
    ) -> Frame:
        """Require the original workspace and selections before returning a page.

        Returns
        -------
        Frame
            The same evidence on every replay of a valid cursor.

        Raises
        ------
        ToolError
            For invalid, expired, evicted or foreign cursors.
        """
        self._expire()
        if isinstance(cursor, str) and len(cursor) == CURSOR_LENGTH:
            for _, snapshot in self._recent:
                if snapshot.size != size or snapshot.request != request:
                    continue
                if cursor in snapshot.pages:
                    return snapshot.read(cursor)
        raise ToolError(
            HTTPStatus.BAD_REQUEST,
            "Invalid or expired portfolio cursor. Restart the ranking.",
        )
