"""Bounded read-only CLI processes for observation and PR enrichment.

For example, ``read_catalogue('leynos')`` terminates the list subprocess after
one complete validated response instead of waiting for transport teardown.

Cuprum owns process creation, teardown and live byte streams through
``ishiban/commands.py``. This module keeps the typed Lody reads: the fixed
argument vectors, the output caps and the protocol framing.
"""

import asyncio
import contextlib
import dataclasses as dc
import re
import typing as typ

from ishiban.catalogue_framing import CatalogueFramer
from ishiban.commands import LODY, Command, LiveStreamError, live_bytes
from ishiban.protocol import Catalogue, ProtocolError, decode_catalogue

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = [
    "MAX_CATALOGUE_BYTES",
    "ReadLimits",
    "json_after_transport",
    "observer_lines",
    "read_catalogue",
    "read_json_object",
]

MAX_CATALOGUE_BYTES = 32 * 1024 * 1024

# Bounds the records held between the observer publisher and a consumer whose
# ingestion is temporarily slow (storage retries). With the per-line cap this
# limits retained memory, so a stalled consumer stops the child instead of
# growing an unbounded queue.
OBSERVER_QUEUE_DEPTH = 256

TRANSPORT_LINE = re.compile(
    rb"\[[A-Za-z0-9_-]+\] Remote Streams transport (?:attached|detached)"
)


@dc.dataclass(frozen=True, slots=True)
class ReadLimits:
    """One bounded read's byte cap, deadline and prelude allowance.

    For example, ``ReadLimits(1_048_576, 20.0)`` states the one-megabyte default
    cap and the twenty-second default deadline together, so a caller cannot
    change one without stating the other.
    """

    max_bytes: int
    deadline_seconds: float
    allow_transport_logs: bool = False


def json_after_transport(buffer: bytearray) -> bytes | None:
    """Skip only Lody's known transport prelude.

    For example, configuration reads need not retain transport log text.

    Returns
    -------
    bytes or None
        The JSON start, or *None* while a prelude line is incomplete.

    Raises
    ------
    ProtocolError
        If a complete non-JSON line is not recognized transport chatter.
    """
    while buffer:
        data = bytes(buffer).lstrip()
        if data.startswith(b"{"):
            return data
        line, separator, rest = data.partition(b"\n")
        if not separator:
            return None
        if line and TRANSPORT_LINE.fullmatch(line.rstrip(b"\r")) is None:
            message = "Unexpected CLI output before JSON."
            raise ProtocolError(message)
        buffer[:] = rest
    return None


@dc.dataclass(slots=True)
class _TransportPrelude:
    """Skip only Lody's known transport chatter before a JSON object begins."""

    is_enabled: bool
    buffer: bytearray = dc.field(default_factory=bytearray)
    is_started: bool = False

    def to_json(self, chunk: bytes) -> bytes | None:
        """Return the JSON bytes once framing may begin, else *None*.

        Returns
        -------
        bytes or None
            This chunk once the object has started, or *None* while more
            transport chatter is needed.
        """
        if not self.is_enabled or self.is_started:
            return chunk
        self.buffer.extend(chunk)
        candidate = json_after_transport(self.buffer)
        if candidate is None:
            return None
        self.is_enabled = False
        self.is_started = True
        return candidate


async def read_json_object(
    args: cabc.Sequence[str],
    *,
    executable: str = "lody",
    limits: ReadLimits,
) -> bytes:
    """Read one bounded *lody* JSON object before the child's transport EOF.

    For example, the catalogue read returns as soon as its root object closes and
    then terminates the still-running child. Cuprum's live byte stream supplies
    the bytes; this function owns the cap, the optional transport prelude and the
    framing.

    Parameters
    ----------
    args : collections.abc.Sequence of str
        The fixed argument vector after the program name.
    executable : str, default ``"lody"``
        The executable the catalogued ``lody`` program binds to for this read.
    limits : ReadLimits
        The stdout cap, the total deadline and whether known transport lines may
        precede the object.

    Returns
    -------
    bytes
        The object, ready for the caller's typed decoder.

    Raises
    ------
    ProtocolError
        If stdout is too large, unrecognized before the object, or never
        completes.
    """
    prelude = _TransportPrelude(is_enabled=limits.allow_transport_logs)
    data = bytearray()
    framer = CatalogueFramer()
    received = 0
    command = Command(LODY, executable, tuple(args))
    async with asyncio.timeout(limits.deadline_seconds):
        async with live_bytes(command) as handle:
            try:
                async for chunk in handle.stdout:
                    received += len(chunk.data)
                    if received > limits.max_bytes:
                        message = "CLI response exceeds its safety bound."
                        raise ProtocolError(message)
                    framed = prelude.to_json(chunk.data)
                    if framed is None:
                        continue
                    data.extend(framed)
                    if framer.feed(framed):
                        # ``consumed_bytes`` is the offset of the closing root
                        # delimiter within the framed bytes. Trailing bytes in
                        # the same chunk (a flood after the object) must not be
                        # returned, or the decoder rejects them.
                        return bytes(data[: framer.consumed_bytes])
            except LiveStreamError as error:
                message = "CLI stdout stream failed before a complete JSON object."
                raise ProtocolError(message) from error
    message = "CLI ended without a complete JSON object."
    raise ProtocolError(message)


async def read_catalogue(workspace: str, executable: str = "lody") -> Catalogue:
    """Return one complete catalogue response with a sixty-second bound.

    For example, a successful empty list remains a valid catalogue, not a
    deletion instruction for previously journalled sessions.

    Returns
    -------
    Catalogue
        A complete, successful workspace catalogue.
    """
    data = await read_json_object(
        ("session", "list", "--workspace", workspace, "--all", "--json"),
        executable=executable,
        limits=ReadLimits(MAX_CATALOGUE_BYTES, 60.0),
    )
    return decode_catalogue(data)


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
        async with live_bytes(command) as handle:
            async for chunk in handle.stdout:
                for line in buffer.feed(chunk.data):
                    await lines.put(line)
    except (LiveStreamError, ProtocolError, OSError) as error:
        # A missing executable raises ``FileNotFoundError`` (an ``OSError``) at
        # launch; a failed stream raises ``LiveStreamError``. Both must reach the
        # waiting consumer, or it would wait forever for a marker. Cancellation
        # is not caught here: it propagates and stops this publisher.
        await lines.put(ProtocolError(str(error)))
    else:
        # Clean end: unblock the consumer with the terminal ``None`` marker. A
        # bounded queue means this waits for room, but the consumer is reading.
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
        pump_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pump_task
