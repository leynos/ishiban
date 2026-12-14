"""Bounded read-only CLI processes for observation and PR enrichment.

For example, ``read_catalogue('leynos')`` terminates the list subprocess after
one complete validated response instead of waiting for transport teardown.
"""

import asyncio
import dataclasses as dc
import re
import typing as typ

from ishiban.catalogue_framing import CatalogueFramer
from ishiban.lody_process_cleanup import _OwnedChild, child
from ishiban.protocol import Catalogue, ProtocolError, decode_catalogue

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = [
    "JsonReadOptions",
    "_OwnedChild",
    "child",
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


def _json_after_transport(
    buffer: bytearray, *, allow_array: bool = False
) -> bytes | None:
    """Skip only Lody's known transport prelude.

    For example, configuration reads need not retain transport log text.

    Returns
    -------
    bytes or None
        The JSON start, or None while a prelude line is incomplete.
    """
    while buffer:
        data = bytes(buffer).lstrip()
        if _starts_json_value(data, allow_array=allow_array):
            return data
        if allow_array and JSON_ARRAY_PREFIX.fullmatch(data):
            return None
        rest = _transport_remainder(data)
        if rest is None:
            return None
        buffer[:] = rest
    return None


async def _open_json_chunks(
    process: asyncio.subprocess.Process,
    *,
    max_bytes: int,
    allow_transport_logs: bool,
    allow_array: bool,
) -> cabc.AsyncIterator[bytes]:
    """Close stdin, validate stdout, and yield bounded JSON chunks.

    Yields
    ------
    bytes
        Bounded stdout chunks beginning at the JSON payload.

    Raises
    ------
    ProtocolError
        If stdout is unavailable or exceeds ``max_bytes``.
    """
    if process.stdin is not None:
        process.stdin.close()
    if process.stdout is None:
        message = "CLI stdout is unavailable."
        raise ProtocolError(message)
    async for chunk in _bounded_json_chunks(
        process.stdout,
        max_bytes,
        allow_transport_logs=allow_transport_logs,
        allow_array=allow_array,
    ):
        yield chunk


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
    async with asyncio.timeout(bounds.deadline_seconds), child(command) as process:
        data = bytearray()
        framer = CatalogueFramer(allow_array=bounds.allow_array)
        async for chunk in _open_json_chunks(
            process,
            max_bytes=bounds.max_bytes,
            allow_transport_logs=bounds.allow_transport_logs,
            allow_array=bounds.allow_array,
        ):
            data.extend(chunk)
            if framer.feed(chunk):
                end = (
                    framer.consumed_bytes if bounds.allow_transport_logs else len(data)
                )
                return bytes(data[:end])
    message = (
        "CLI ended without a complete JSON value."
        if bounds.allow_array
        else "CLI ended without a complete JSON object."
    )
    raise ProtocolError(message)


async def read_json_object(
    command: tuple[str, ...],
    *,
    max_bytes: int = 1_048_576,
    deadline_seconds: float = 20,
    allow_transport_logs: bool = False,
) -> bytes:
    """Read one bounded CLI JSON object before transport EOF.

    For example, configuration reads may opt into known Lody transport chatter.

    Returns
    -------
    bytes
        The object, ready for the caller's typed decoder.
    """
    return await read_json_value(
        command,
        JsonReadOptions(
            max_bytes=max_bytes,
            deadline_seconds=deadline_seconds,
            allow_transport_logs=allow_transport_logs,
            allow_array=False,
        ),
    )


async def _bounded_json_chunks(
    stdout: asyncio.StreamReader,
    max_bytes: int,
    *,
    allow_transport_logs: bool,
    allow_array: bool = False,
) -> cabc.AsyncIterator[bytes]:
    """Remove known Lody chatter from bounded transport before JSON framing.

    For example, an incomplete transport line waits for the next pipe chunk.

    Yields
    ------
    bytes
        Transport chunks beginning at the JSON object or array.
    """
    prelude = bytearray()
    async for chunk in _bounded_chunks(stdout, max_bytes):
        if not allow_transport_logs:
            yield chunk
            continue
        prelude.extend(chunk)
        candidate = _json_after_transport(prelude, allow_array=allow_array)
        if candidate is None:
            continue
        allow_transport_logs = False
        yield candidate


async def _bounded_chunks(
    stdout: asyncio.StreamReader, max_bytes: int
) -> cabc.AsyncIterator[bytes]:
    """Count raw pipe bytes before parsing; for example, chatter uses the bound.

    Yields
    ------
    bytes
        Raw chunks while the configured bound is respected.

    Raises
    ------
    ProtocolError
        If the subprocess emits more than the allowed raw bytes.
    """
    received = 0
    while chunk := await stdout.read(65_536):
        received += len(chunk)
        if received > max_bytes:
            message = "CLI response exceeds its safety bound."
            raise ProtocolError(message)
        yield chunk


async def read_catalogue(workspace: str, executable: str = "lody") -> Catalogue:
    """Return one complete catalogue response with a sixty-second bound.

    For example, a successful empty list remains a valid catalogue, not a
    deletion instruction for previously journalled sessions.

    Returns
    -------
    Catalogue
        A complete, successful workspace catalogue.

    """
    command = (
        executable,
        "session",
        "list",
        "--workspace",
        workspace,
        "--all",
        "--json",
    )
    data = await read_json_object(
        command, max_bytes=MAX_CATALOGUE_BYTES, deadline_seconds=60
    )
    return decode_catalogue(data)
