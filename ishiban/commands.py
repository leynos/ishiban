"""Declare, build and read the allowlisted CLI programs Ishiban executes.

For example, ``read_json_object(lody_command("session", "list", "--json"))``
runs one bounded ``lody`` read through Cuprum's catalogue, executable binding and
owned live byte streams.

Cuprum decides *which* documented CLI a call site may reach; this module owns the
fixed argument vectors, the output bounds and the framing seams. Keeping the
catalogue in one place means an unknown program fails while a command is built,
before any child exists.
"""

import asyncio
import contextlib
import dataclasses as dc
import re
import typing as typ

import cuprum

from ishiban.catalogue_framing import CatalogueFramer
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = [
    "GH",
    "ISHIBAN_CATALOGUE",
    "LODY",
    "command_scope",
    "github_command",
    "json_after_transport",
    "lody_command",
    "observer_lines",
    "read_json_object",
]

LODY = cuprum.Program("lody")
GH = cuprum.Program("gh")

# A cancelled or timed-out read must give the child the same three-second grace
# the previous adapter allowed before SIGKILL.
CANCEL_GRACE_SECONDS = 3.0

TRANSPORT_LINE = re.compile(
    rb"\[[A-Za-z0-9_-]+\] Remote Streams transport (?:attached|detached)"
)

# The project's own catalogue: only these two documented CLIs may run. Cuprum
# stores the documentation links for downstream tooling; it never dereferences
# them, so the vendored guides are named rather than fetched.
ISHIBAN_CATALOGUE = cuprum.ProgramCatalogue(projects=(
    cuprum.ProjectSettings(
        name="lody-cli",
        programs=(LODY,),
        documentation_locations=("docs/cuprum-users-guide.md",),
    ),
    cuprum.ProjectSettings(
        name="github-cli",
        programs=(GH,),
        documentation_locations=("docs/cuprum-users-guide.md",),
    ),
))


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


@contextlib.asynccontextmanager
async def command_scope(
    *, lody_executable: str = "lody"
) -> cabc.AsyncIterator[None]:
    """Activate the project catalogue and bind ``lody`` to one executable.

    For example, the collector and the API both enter this scope so every CLI
    they run is one of the catalogue's programs. A test that supplies an
    absolute fake executable exercises the same binding path production uses for
    a ``PATH`` lookup.

    Parameters
    ----------
    lody_executable : str, default ``"lody"``
        The ``lody`` executable or a test fixture path. A bare name is resolved
        on ``PATH``; an absolute path runs exactly that file.

    Yields
    ------
    None
        The narrowed command scope.
    """
    with (
        cuprum.scoped(catalogue=ISHIBAN_CATALOGUE),
        cuprum.bind_executable(LODY, lody_executable, allow_relative=True),
    ):
        yield


def _context() -> cuprum.ExecutionContext:
    """Return the execution policy every bounded read shares.

    Returns
    -------
    cuprum.ExecutionContext
        Settings matching the documented three-second teardown grace.
    """
    return cuprum.ExecutionContext(cancel_grace=CANCEL_GRACE_SECONDS)


def lody_command(
    *argv: cuprum.ArgValue,
    catalogue: cuprum.ProgramCatalogue = ISHIBAN_CATALOGUE,
) -> cuprum.SafeCmd:
    """Build a fixed ``lody`` argument vector from the project catalogue.

    For example, ``lody_command("session", "list", "--json")`` passes its
    arguments as one vector and never invokes a shell.

    Returns
    -------
    cuprum.SafeCmd
        The catalogued command, ready to run inside ``command_scope``.
    """
    return cuprum.sh.make(LODY, catalogue=catalogue)(*argv)


def github_command(
    *argv: cuprum.ArgValue,
    catalogue: cuprum.ProgramCatalogue = ISHIBAN_CATALOGUE,
) -> cuprum.SafeCmd:
    """Build a fixed ``gh`` argument vector from the project catalogue.

    Returns
    -------
    cuprum.SafeCmd
        The catalogued command, ready to run inside ``command_scope``.
    """
    return cuprum.sh.make(GH, catalogue=catalogue)(*argv)


async def _discard(reader: cuprum.ByteStreamReader) -> None:
    """Drain a child's stderr without retaining any of its content.

    For example, a child that writes megabytes of diagnostics can never fill a
    pipe nobody reads. Cuprum always pipes both streams for ``start_bytes``, so
    every live read must consume the one it does not want.

    Parameters
    ----------
    reader : cuprum.ByteStreamReader
        The live stderr reader Cuprum owns for this child.
    """
    async for _chunk in reader:
        pass


@contextlib.asynccontextmanager
async def _drained_stderr(
    handle: cuprum.RunningBytesCommand,
) -> cabc.AsyncIterator[None]:
    """Own a stderr drain task for exactly as long as the handle is open.

    Yields
    ------
    None
        The child's stderr is being drained and discarded.
    """
    drain = asyncio.create_task(_discard(handle.stderr))
    try:
        yield
    finally:
        drain.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await drain


@dc.dataclass(slots=True)
class _TransportPrelude:
    """Skip only Lody's known transport chatter before a JSON object begins."""

    is_enabled: bool
    buffer: bytearray = dc.field(default_factory=bytearray)
    is_started: bool = False

    def to_json(self, chunk: bytes) -> bytes | None:
        """Return the JSON bytes once framing may begin, else ``None``.

        Returns
        -------
        bytes or None
            This chunk once the object has started, or ``None`` while more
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
    command: cuprum.SafeCmd,
    *,
    max_bytes: int,
    deadline_seconds: float,
    lody_executable: str = "lody",
    allow_transport_logs: bool = False,
) -> bytes:
    """Read one bounded CLI JSON object before the child's transport EOF.

    For example, the catalogue read returns as soon as its root object closes and
    then terminates the still-running child. Cuprum's ``start_bytes`` supplies
    the live bytes; this function owns the byte cap, the optional transport
    prelude and the framing.

    ``stdin`` carries an empty payload, so the child sees end-of-file rather than
    an inherited terminal. ``stderr`` is drained and discarded concurrently.

    Parameters
    ----------
    command : cuprum.SafeCmd
        A catalogued, shell-free command whose stdout carries one JSON object.
    max_bytes : int
        Maximum stdout bytes accepted before framing.
    deadline_seconds : float
        Maximum run time in seconds, including bounded reads.
    lody_executable : str, default ``"lody"``
        The executable the catalogued ``lody`` program binds to for this read.
    allow_transport_logs : bool, default False
        Whether to skip known Lody transport lines before the object.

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
    prelude = _TransportPrelude(is_enabled=allow_transport_logs)
    data = bytearray()
    framer = CatalogueFramer()
    async with asyncio.timeout(deadline_seconds):
        async with (
            command_scope(lody_executable=lody_executable),
            await command.start_bytes(
                output=cuprum.RunOutputOptions(capture=False),
                stdin=cuprum.StdinInput(data=b""),
                context=_context(),
            ) as handle,
            _drained_stderr(handle),
        ):
            async for chunk in handle.stdout:
                framed = prelude.to_json(chunk.data)
                if framed is None:
                    continue
                data.extend(framed)
                if framer.feed(framed):
                    end = framer.consumed_bytes if allow_transport_logs else len(data)
                    return bytes(data[:end])
    message = "CLI ended without a complete JSON object."
    raise ProtocolError(message)


async def read_bounded_bytes(
    command: cuprum.SafeCmd,
    *,
    max_bytes: int,
    deadline_seconds: float,
    stdin: bytes,
) -> tuple[bytes, int]:
    """Run one CLI to completion, bounding stdout and discarding stderr.

    For example, a ``gh`` GraphQL batch streams its request on stdin and returns
    the CLI exit status beside a bounded response. The bound is enforced while
    reading, so an oversized response is rejected instead of being retained.

    Parameters
    ----------
    command : cuprum.SafeCmd
        A catalogued, shell-free command.
    max_bytes : int
        Maximum stdout bytes accepted.
    deadline_seconds : float
        Maximum run time in seconds, including bounded reads.
    stdin : bytes
        The complete request payload.

    Returns
    -------
    tuple[bytes, int]
        The stdout payload and the CLI exit status.

    Raises
    ------
    ProtocolError
        If stdout exceeds ``max_bytes`` or a live stream fails.
    """
    chunks = bytearray()
    async with asyncio.timeout(deadline_seconds):
        async with (
            await command.start_bytes(
                output=cuprum.RunOutputOptions(capture=False),
                stdin=cuprum.StdinInput(data=stdin),
                context=_context(),
            ) as handle,
            _drained_stderr(handle),
        ):
            async for chunk in handle.stdout:
                chunks.extend(chunk.data)
                if len(chunks) > max_bytes:
                    message = "GitHub response exceeds its bound."
                    raise ProtocolError(message)
            result = await handle.wait()
    return bytes(chunks), result.exit_code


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
        """Yield every complete line in ``chunk``, retaining any remainder.

        Yields
        ------
        bytes
            One complete line without its trailing newline.

        Raises
        ------
        ProtocolError
            If a line without a terminator exceeds ``max_line_bytes``.
        """
        self.remainder.extend(chunk)
        while (index := self.remainder.find(b"\n")) >= 0:
            line = bytes(self.remainder[:index])
            del self.remainder[: index + 1]
            self._require_bound(line)
            yield line
        self._require_bound(self.remainder)

    def _require_bound(self, line: bytes | bytearray) -> None:
        """Reject a line that outgrew its transport bound."""
        if len(line) > self.max_line_bytes:
            message = "Observer record exceeds the one-megabyte limit."
            raise ProtocolError(message)


@contextlib.asynccontextmanager
async def observer_lines(
    command: cuprum.SafeCmd,
    *,
    max_line_bytes: int,
    lody_executable: str = "lody",
) -> cabc.AsyncIterator[cabc.AsyncIterator[bytes]]:
    """Stream one observer's raw JSONL lines while the child stays live.

    For example, the follow observer reads each record as soon as its newline
    arrives, and leaving the block terminates and reaps the child. ``stderr`` is
    drained concurrently so a chatty child cannot block on it.

    Raw bytes are framed here rather than through ``SafeCmd.lines()``: the
    append-only journal stores each record exactly as the child wrote it, and a
    decoded line stream would replace undecodable bytes and drop the terminator.

    Parameters
    ----------
    command : cuprum.SafeCmd
        The catalogued ``lody session observe --follow`` command.
    max_line_bytes : int
        Maximum bytes for one line, excluding its terminator.
    lody_executable : str, default ``"lody"``
        The executable the catalogued ``lody`` program binds to.

    Yields
    ------
    collections.abc.AsyncIterator[bytes]
        Complete lines, without their terminating newline.

    Raises
    ------
    ProtocolError
        If a line exceeds ``max_line_bytes`` or the stream fails.
    """
    lines: asyncio.Queue[bytes | ProtocolError | None] = asyncio.Queue()
    buffer = _LineBuffer(max_line_bytes=max_line_bytes)

    async def pump() -> None:
        """Publish complete lines, then a terminal marker or failure."""
        try:
            async with (
                command_scope(lody_executable=lody_executable),
                await command.start_bytes(
                    output=cuprum.RunOutputOptions(capture=False),
                    stdin=cuprum.StdinInput(data=b""),
                    context=_context(),
                ) as handle,
                _drained_stderr(handle),
            ):
                async for chunk in handle.stdout:
                    for line in buffer.feed(chunk.data):
                        await lines.put(line)
        except (cuprum.LiveStreamError, ProtocolError) as error:
            lines.put_nowait(ProtocolError(str(error)))
        else:
            lines.put_nowait(None)

    async def reader() -> cabc.AsyncIterator[bytes]:
        """Re-yield queued lines until the child ends or fails."""
        while (item := await lines.get()) is not None:
            if isinstance(item, ProtocolError):
                raise item
            yield item

    pump_task = asyncio.create_task(pump())
    try:
        yield reader()
    finally:
        # Cancelling the pump stops the child through start_bytes's teardown.
        pump_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pump_task
