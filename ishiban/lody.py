"""Bounded read-only CLI processes for observation and PR enrichment.

For example, ``read_catalogue('leynos')`` terminates the list subprocess after
one complete validated response instead of waiting for transport teardown.

Cuprum owns process creation, teardown and live byte streams through
``ishiban/commands.py``. This module keeps the typed Lody reads: the fixed
argument vectors, the output caps and the protocol framing.
"""

import asyncio
import dataclasses as dc
import re
import typing as typ

from ishiban.catalogue_framing import CatalogueFramer
from ishiban.commands import LODY, Command, live_bytes, stream_failure_guard
from ishiban.lody_observer import observer_lines
from ishiban.protocol import Catalogue, ProtocolError, decode_catalogue

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = [
    "MAX_CATALOGUE_BYTES",
    "JsonReadOptions",
    "ReadLimits",
    "json_after_transport",
    "observer_lines",
    "read_catalogue",
    "read_json_object",
    "read_json_value",
]

MAX_CATALOGUE_BYTES = 32 * 1024 * 1024


TRANSPORT_LINE = re.compile(
    rb"\[[A-Za-z0-9_-]+\] Remote Streams transport (?:attached|detached)"
)
JSON_ARRAY_START = re.compile(rb"\[\s*(?:\]|\{)")
JSON_ARRAY_PREFIX = re.compile(rb"\[\s*\Z")


def _starts_json_value(data: bytes, *, allow_array: bool) -> bool:
    """Recognize a permitted JSON root after a transport prelude.

    Returns
    -------
    bool
        Whether the data starts with an allowed object or array root.
    """
    return data.startswith(b"{") or (
        allow_array and JSON_ARRAY_START.match(data) is not None
    )


def _transport_remainder(data: bytes) -> bytes | None:
    """Validate one complete transport prelude line before discarding it.

    Returns
    -------
    bytes or None
        Remaining bytes, or ``None`` while the line is incomplete.

    Raises
    ------
    ProtocolError
        If the complete line is not recognized transport chatter.
    """
    line, separator, rest = data.partition(b"\n")
    if not separator:
        return None
    if line and TRANSPORT_LINE.fullmatch(line.rstrip(b"\r")) is None:
        message = "Unexpected CLI output before JSON."
        raise ProtocolError(message)
    return rest


def json_after_transport(
    buffer: bytearray, *, allow_array: bool = False
) -> bytes | None:
    """Skip only Lody's known transport prelude.

    For example, configuration reads need not retain transport log text.

    Returns
    -------
    bytes or None
        The JSON start, or *None* while a prelude line is incomplete.
    """
    while buffer:
        data = bytes(buffer).lstrip()
        if _starts_json_value(data, allow_array=allow_array):
            return data
        # A root array may begin ``[\n``; until its first item arrives the
        # prefix is still a plausible array, not a malformed transport line.
        if allow_array and JSON_ARRAY_PREFIX.fullmatch(data):
            return None
        rest = _transport_remainder(data)
        if rest is None:
            return None
        buffer[:] = rest
    return None


@dc.dataclass(slots=True)
class _TransportPrelude:
    """Skip only Lody's known transport chatter before a JSON value begins."""

    is_enabled: bool
    allow_array: bool = False
    buffer: bytearray = dc.field(default_factory=bytearray)
    is_started: bool = False

    def to_json(self, chunk: bytes) -> bytes | None:
        """Return the JSON bytes once framing may begin, else *None*.

        Returns
        -------
        bytes or None
            This chunk once the value has started, or *None* while more
            transport chatter is needed.
        """
        if not self.is_enabled or self.is_started:
            return chunk
        self.buffer.extend(chunk)
        candidate = json_after_transport(self.buffer, allow_array=self.allow_array)
        if candidate is None:
            return None
        self.is_enabled = False
        self.is_started = True
        return candidate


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


@dc.dataclass(frozen=True, slots=True)
class JsonReadOptions:
    """Bounds and framing policy for one CLI JSON container read.

    ``allow_array`` defaults to false, and ``read_json_value`` with no options
    uses these defaults. Callers that expect a root array opt in explicitly.
    """

    max_bytes: int = 1_048_576
    deadline_seconds: float = 20
    allow_transport_logs: bool = False
    allow_array: bool = False


async def read_json_value(
    command: tuple[str, ...],
    options: JsonReadOptions | None = None,
) -> bytes:
    """Read one framed JSON container before transport EOF or linger.

    Omitting ``options`` uses ``JsonReadOptions()``, which requires a root
    object. For example, ``read_json_value(cmd, JsonReadOptions())`` waits for
    an object end, while ``JsonReadOptions(allow_array=True)`` also accepts a
    root array.

    The vector begins with the executable, matching ``ReadLimits`` callers:
    ``read_json_value(("lody", "session", "list", "--json"))`` binds that
    executable to the catalogued ``lody`` program for one read.

    Returns
    -------
    bytes
        Complete root JSON object or array, excluding trailing transport chatter.

    Raises
    ------
    ProtocolError
        If stdout is unavailable, too large, or incomplete.
    """
    bounds = options if options is not None else JsonReadOptions()
    executable, *args = command
    prelude = _TransportPrelude(
        is_enabled=bounds.allow_transport_logs,
        allow_array=bounds.allow_array,
    )
    data = bytearray()
    framer = CatalogueFramer(allow_array=bounds.allow_array)
    received = 0
    command_value = Command(LODY, executable, tuple(args))
    async with asyncio.timeout(bounds.deadline_seconds):
        message = "CLI stdout stream failed before a complete JSON value."
        with stream_failure_guard(message):
            async with live_bytes(command_value) as handle:
                async for chunk in handle.stdout:
                    received += len(chunk.data)
                    if received > bounds.max_bytes:
                        message = "CLI response exceeds its safety bound."
                        raise ProtocolError(message)
                    framed = prelude.to_json(chunk.data)
                    if framed is None:
                        continue
                    data.extend(framed)
                    if framer.feed(framed):
                        # ``consumed_bytes`` is the offset of the closing root
                        # delimiter within the framed bytes. Trailing bytes in
                        # the same chunk (a flood after the value) must not be
                        # returned, or the decoder rejects them.
                        return bytes(data[: framer.consumed_bytes])
    message = (
        "CLI ended without a complete JSON value."
        if bounds.allow_array
        else "CLI ended without a complete JSON object."
    )
    raise ProtocolError(message)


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
        message = "CLI stdout stream failed before a complete JSON object."
        with stream_failure_guard(message):
            async with live_bytes(command) as handle:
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
