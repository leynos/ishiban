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
from ishiban.commands import LODY, Command, LiveStreamError, live_bytes
from ishiban.lody_observer import observer_lines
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
        # The try wraps the whole context so a ``LiveStreamError`` raised from
        # the block's own ``__aexit__`` -- a late stream failure during teardown
        # after the object already closed -- is translated too, not just one
        # raised inside the read loop.
        try:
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
