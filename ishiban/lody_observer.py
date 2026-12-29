"""Stream one observer's raw JSONL lines while its child stays live.

For example, ``observer_lines("leynos")`` yields each record as soon as its
newline arrives and terminates the still-running child when the caller leaves the
block. Raw bytes are framed here rather than through ``SafeCmd.lines()`` because
the journal stores each record exactly as the child wrote it.

The hand-off queue between the publisher and the consumer is bounded, so a
consumer stalled by storage retries stops the publisher and, through Cuprum's
backpressure, the child, instead of growing an unbounded buffer.
"""

import asyncio
import contextlib
import dataclasses as dc
import typing as typ

from ishiban.commands import LODY, Command, live_bytes, stream_failure_guard
from ishiban.lody_admission import ACTIVE
from ishiban.lody_budget import Lane
from ishiban.lody_feedback import Feedback, RoomWarnings
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = ["OBSERVER_QUEUE_DEPTH", "ROOM_LINE", "observer_lines"]

# Bounds the records held between the observer publisher and a consumer whose
# ingestion is temporarily slow (storage retries). With the per-line cap this
# limits retained memory, so a stalled consumer stops the child instead of
# growing an unbounded queue.
OBSERVER_QUEUE_DEPTH = 256


@dc.dataclass(slots=True)
class _LineBuffer:
    """Split raw stdout chunks on newlines within a per-line byte budget.

    For example, a JSONL record that spans several pipe reads is joined into one
    line; an unterminated line beyond the budget is a protocol error rather than
    unbounded growth.
    """

    max_line_bytes: int
    remainder: bytearray = dc.field(default_factory=bytearray)

    def feed(self, chunk: bytes) -> cabc.Iterator[bytes]:
        """Yield every complete line in *chunk*, retaining any remainder.

        Each yielded value is the child's own record bytes, terminator included,
        because the append-only journal stores them exactly as written.

        Yields
        ------
        bytes
            One complete line, including its trailing newline.

        A line without a terminator that exceeds ``max_line_bytes`` is rejected
        with :class:`ishiban.protocol.ProtocolError` by ``_require_bound``.
        """
        self.remainder.extend(chunk)
        while (index := self.remainder.find(b"\n")) >= 0:
            line = bytes(self.remainder[: index + 1])
            del self.remainder[: index + 1]
            self._require_bound(line[:-1])
            yield line
        self._require_bound(self.remainder)

    def flush(self) -> bytes | None:
        """Return a final unterminated line at a clean end of stream, if any.

        JSON Lines permits a last record with no trailing newline. A complete
        record that the child wrote and then exited is delivered here rather
        than dropped; an empty remainder yields ``None``. Trailing bytes beyond
        ``max_line_bytes`` are rejected by ``_require_bound`` with
        :class:`ishiban.protocol.ProtocolError`.

        Returns
        -------
        bytes or None
            The final record bytes without a terminator, or ``None`` when the
            stream ended on a line boundary.
        """
        if not self.remainder:
            return None
        self._require_bound(self.remainder)
        line = bytes(self.remainder)
        self.remainder.clear()
        return line

    def _require_bound(self, line: bytes | bytearray) -> None:
        """Reject a line that outgrew its transport bound.

        Raises
        ------
        ProtocolError
            If ``line`` is longer than ``max_line_bytes``.
        """
        if len(line) > self.max_line_bytes:
            message = "Observer record exceeds the one-megabyte limit."
            raise ProtocolError(message)


ROOM_LINE = rb'{"type":"error","error":"Room unavailable ({\"status\":429})"}'


def _room_sink(
    lines: asyncio.Queue[bytes | ProtocolError | None],
) -> cabc.Callable[[bytes], cabc.Awaitable[None]]:
    """Translate only exact warnings emitted by the attached child.

    Returns
    -------
    Callable
        A fresh per-child framer, independent of the stdout sequence.
    """
    warnings = RoomWarnings()

    async def receive(chunk: bytes) -> None:
        """Send public health notices without logging session identifiers."""
        for session, delay in warnings.feed(chunk):
            if admission := ACTIVE.get():
                with contextlib.suppress(ProtocolError):
                    await admission.room(session, delay)
            await lines.put(ROOM_LINE)

    return receive


async def _follow(
    command: Command,
    buffer: _LineBuffer,
    lines: asyncio.Queue[bytes | ProtocolError | None],
) -> None:
    """Release the start reservation on first output, without crediting recovery."""
    admission = ACTIVE.get()
    lane = Lane("session.follow")
    if admission:
        await admission.wait_for_attachment()
    token = await admission.start(lane) if admission else 0
    async with live_bytes(command, stderr_sink=_room_sink(lines)) as handle:
        async for chunk in handle.stdout:
            if token and admission:
                await admission.apply(
                    lambda state, ticket=token: state.finish(
                        lane, ticket, Feedback("success"), (admission.clock(), 0)
                    )
                )
                token = 0
            for line in buffer.feed(chunk.data):
                await lines.put(line)


async def _publish_lines(
    executable: str,
    workspace: str,
    buffer: _LineBuffer,
    lines: asyncio.Queue[bytes | ProtocolError | None],
) -> None:
    """Publish one observer's records, then a terminal marker or failure.

    For example, a live stream failure, an unrecognized line or a launch failure
    reaches the consumer as a :class:`ProtocolError` instead of ending the stream
    quietly. A caller that stops reading makes ``lines.put`` block, which stops
    this publisher; that backpressure bounds retained memory.

    Parameters
    ----------
    executable : str
        The executable the catalogued ``lody`` program binds to.
    workspace : str
        The workspace selector passed to ``lody session observe``.
    buffer : _LineBuffer
        The per-line framing state for this child.
    lines : asyncio.Queue
        The bounded queue shared with the consumer.
    """
    args = ("session", "observe", "--workspace", workspace, "--all", "--jsonl")
    command = Command(LODY, executable, (*args, "--follow"))
    try:
        with stream_failure_guard("Observer stream failed."):
            await _follow(command, buffer, lines)
        # JSON Lines permits a final record with no trailing newline. Flush it
        # inside the ``try`` so an over-long remainder is translated like any
        # other bound violation, rather than escaping without a marker.
        final_line = buffer.flush()
        if final_line is not None:
            await lines.put(final_line)
    except ProtocolError as error:
        # A failed live stream or a malformed record reaches the waiting
        # consumer as a protocol failure, or it would wait for a marker forever.
        # ``ProtocolError`` is caught here, before the broader ``ValueError``
        # clause below, so its own message is kept.
        await lines.put(ProtocolError(str(error)))
    except OSError, ValueError:
        # A missing or unexecutable program raises ``FileNotFoundError`` or a
        # permission error at launch; an invalid executable binding raises
        # ``InvalidExecutableBindingError`` (a ``ValueError``) before the child
        # starts. Both reach the waiting consumer as a fixed diagnostic, because
        # the exception text can name a private filesystem path and the collector
        # persists ``str(error)`` in its health row. Cancellation is not caught:
        # it propagates and stops this publisher.
        message = "Observer could not be started."
        await lines.put(ProtocolError(message))
    except Exception:  # ruff: ignore[blind-except] - a terminal marker must always follow, whatever failed.
        # Any other failure, such as an unexpected Cuprum error or one raised
        # during teardown, must still leave a terminal marker. Without one the
        # consumer waits on ``lines.get`` forever and the collector never
        # reconnects. ``CancelledError`` is a ``BaseException``, so cancellation
        # still stops this publisher without a marker.
        message = "Observer stream failed unexpectedly."
        await lines.put(ProtocolError(message))
    else:
        # Unblock the consumer with the terminal ``None`` marker. A bounded queue
        # means this waits for room, but the consumer is reading.
        await lines.put(None)


async def _queued_lines(
    lines: asyncio.Queue[bytes | ProtocolError | None],
) -> cabc.AsyncIterator[bytes]:
    """Re-yield queued observer records until the child ends or fails.

    Yields
    ------
    bytes
        One complete line, including its terminating newline.

    A publisher-reported live-stream or launch failure is re-raised from the
    queue as :class:`ishiban.protocol.ProtocolError`.
    """
    while (item := await lines.get()) is not None:
        if isinstance(item, ProtocolError):
            raise item
        yield item


@contextlib.asynccontextmanager
async def observer_lines(
    workspace: str,
    *,
    executable: str = "lody",
    max_line_bytes: int,
) -> cabc.AsyncIterator[cabc.AsyncIterator[bytes]]:
    """Stream one observer's raw JSONL lines while the child stays live.

    For example, the follow observer reads each record as soon as its newline
    arrives, and leaving the block terminates and reaps the child. Raw bytes are
    framed here rather than through ``SafeCmd.lines()``: the journal stores each
    record exactly as the child wrote it, so a decoded line stream would replace
    undecodable bytes and drop the terminator.

    Parameters
    ----------
    workspace : str
        The workspace selector passed to ``lody session observe``.
    executable : str, default ``"lody"``
        The executable the catalogued ``lody`` program binds to.
    max_line_bytes : int
        Maximum bytes for one line, excluding its terminator.

    Yields
    ------
    collections.abc.AsyncIterator[bytes]
        Complete lines, including their terminating newline, exactly as the child
        wrote them.

    A line longer than ``max_line_bytes``, or a live stream that fails, reaches
    the consumer as :class:`ishiban.protocol.ProtocolError` from the queued
    reader.

    The queue is bounded to :data:`OBSERVER_QUEUE_DEPTH` lines. A consumer that
    falls behind (for example while the journal is unavailable) therefore stops
    the publisher at ``await lines.put``; the publisher stops reading Cuprum's
    live stream; and Cuprum's own backpressure reaches the child. Memory is
    bounded by the queue depth times the per-line byte limit.
    """
    lines: asyncio.Queue[bytes | ProtocolError | None] = asyncio.Queue(
        maxsize=OBSERVER_QUEUE_DEPTH
    )
    pump_task = asyncio.create_task(
        _publish_lines(
            executable, workspace, _LineBuffer(max_line_bytes=max_line_bytes), lines
        )
    )
    try:
        yield _queued_lines(lines)
    finally:
        # Cancelling the pump stops the child through Cuprum's teardown, and
        # releases a publisher blocked on a full queue.
        await _cancel_and_join_pump(pump_task)


async def _cancel_and_join_pump(pump_task: asyncio.Task[None]) -> None:
    """Cancel the publisher and join its teardown without hiding cancellation.

    For example, if the caller is cancelled while this join runs, the pump is
    still fully torn down, and the caller's ``CancelledError`` then propagates
    instead of being absorbed. ``asyncio.wait`` observes the pump's completion
    without transferring either the caller's cancellation or the pump's own
    exception; the pump's failure is not raised here, because the observer ends
    either way.

    Parameters
    ----------
    pump_task : asyncio.Task of None
        The observer publisher owned by this context.

    Raises
    ------
    asyncio.CancelledError
        If the caller was cancelled; the pump is nevertheless fully reaped.
    """
    pump_task.cancel()
    was_cancelled = False
    while not pump_task.done():
        try:
            await asyncio.wait({pump_task})
        except asyncio.CancelledError:
            was_cancelled = True
    if was_cancelled:
        raise asyncio.CancelledError
    # The pump ends either by our cancellation (its own CancelledError) or by
    # publishing its terminal marker; neither is an error to surface here.
    with contextlib.suppress(asyncio.CancelledError):
        pump_task.result()
