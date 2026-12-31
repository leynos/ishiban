"""Declare the allowlisted programs Ishiban may execute and run them via Cuprum.

For example, ``Command(LODY, "lody", ("session", "list", "--json"))`` names one
catalogued read that :func:`live_bytes` can start under Cuprum.

This is the only module that imports Cuprum. It owns the program catalogue, the
executable binding, and the execution policy every bounded read shares. Protocol
framing and decoding stay with their protocol modules, ``ishiban/lody.py``,
``ishiban/github_transport.py`` and ``ishiban/roadmap_exporter.py``.

Cuprum enforces program identity in two places. The catalogue rejects an unknown
program while a command is built, and the active scope refuses a program that is
not in it before a child starts. Ishiban uses both: the catalogue is the
repository-wide allowlist, and each call enters a scope holding only that
catalogue.
"""

import asyncio
import contextlib
import contextvars
import os
import pathlib
import typing as typ

import cuprum

# Re-exported so callers that frame live bytes translate Cuprum's stream failure
# into the repository's own protocol error without importing Cuprum themselves.
from cuprum import LiveStreamError

from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = [
    "GH",
    "GIT",
    "ISHIBAN_CATALOGUE",
    "LODY",
    "MAPSPLICE",
    "ON_CHILD",
    "ByteRead",
    "Command",
    "LiveStreamError",
    "execution_context",
    "live_bytes",
    "run_bytes",
    "stream_failure_guard",
]

LODY = cuprum.Program("lody")
GH = cuprum.Program("gh")
GIT = cuprum.Program("git")
MAPSPLICE = cuprum.Program("mapsplice")

# A cancelled or timed-out read gives the child the same three-second grace the
# previous in-house adapter allowed before SIGKILL.
CANCEL_GRACE_SECONDS = 3.0

# A caller binds this to learn the process ID of a child as soon as it starts.
# It must return at once and must not signal the child.
ON_CHILD = contextvars.ContextVar["cabc.Callable[[int], None] | None"](
    "command_on_child", default=None
)

# Cuprum stores the documentation links for downstream tooling; it never
# dereferences them, so the vendored guides are named rather than fetched.
ISHIBAN_CATALOGUE = cuprum.ProgramCatalogue(
    projects=(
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
        cuprum.ProjectSettings(
            name="git-cli",
            programs=(GIT,),
            documentation_locations=("docs/cuprum-users-guide.md",),
        ),
        cuprum.ProjectSettings(
            name="mapsplice-cli",
            programs=(MAPSPLICE,),
            documentation_locations=("docs/cuprum-users-guide.md",),
        ),
    )
)


class Command(typ.NamedTuple):
    """One catalogued program invocation: identity, executable and arguments.

    For example, ``Command(GH, "gh", ("api", "graphql", "--input", "-"))`` binds
    the logical ``gh`` program to the ``gh`` executable with a fixed argument
    vector, so no caller can pass a shell string or forget the program.
    """

    program: cuprum.Program
    executable: str
    args: tuple[cuprum.ArgValue, ...]


class ByteRead(typ.NamedTuple):
    """The bound, deadline, request and failure message of one complete read.

    For example, ``ByteRead(2_097_152, 45.0, request, "GitHub response exceeds
    its bound.")`` states the whole contract of one ``gh`` batch in one value.
    """

    max_bytes: int
    deadline_seconds: float
    request: bytes
    overrun_message: str


def execution_context() -> cuprum.ExecutionContext:
    """Return the execution policy every bounded read shares.

    Returns
    -------
    cuprum.ExecutionContext
        Settings matching the documented three-second teardown grace.
    """
    return cuprum.ExecutionContext(cancel_grace=CANCEL_GRACE_SECONDS)


@contextlib.contextmanager
def stream_failure_guard(message: str) -> cabc.Iterator[None]:
    """Translate a live stdout failure into the repository's protocol error.

    For example, a ``gh`` batch whose stdout drain fails mid-response must
    report ``ProtocolError``: the GitHub transport catches that type to mark one
    batch unavailable and keep earlier successful batches, while
    ``LiveStreamError`` is a ``RuntimeError`` that would bypass the clause and
    abort the whole refresh.

    Wrap the entire ``live_bytes`` block, not only the read loop. Cuprum also
    raises ``LiveStreamError`` from the block's own ``__aexit__`` when teardown
    reveals a late stream failure after the payload already arrived.

    Parameters
    ----------
    message : str
        The fixed protocol diagnostic this boundary reports.

    Yields
    ------
    None
        The guarded block.

    Raises
    ------
    ProtocolError
        If the guarded block fails with a live stream error.
    """
    # Imported here so this module stays free of the Lody protocol's exceptions
    # at import time while still raising the repository's own error type.
    from ishiban.protocol import ProtocolError

    try:
        yield
    except LiveStreamError as error:
        raise ProtocolError(message) from error


@contextlib.contextmanager
def _authorized(command: Command) -> cabc.Iterator[None]:
    """Activate the project catalogue and bind one replacement executable.

    For example, a test that supplies an absolute fake executable exercises the
    same binding path production uses for a ``PATH`` lookup. When the executable
    names the program itself, no binding is needed and the platform resolves the
    name.

    Parameters
    ----------
    command : Command
        The invocation whose program the scope must allow and bind.

    Yields
    ------
    None
        The narrowed command scope.
    """
    with cuprum.scoped(catalogue=ISHIBAN_CATALOGUE):
        if command.executable == command.program:
            yield
        else:
            with cuprum.bind_executable(
                command.program,
                _anchored_executable(command.executable),
                allow_relative=True,
            ):
                yield


def _anchored_executable(executable: str) -> str:
    """Anchor an executable that names a file so it is not a ``PATH`` lookup.

    Cuprum validates a binding through ``PurePath(...).as_posix()``, which
    normalizes ``./lody`` to ``lody`` and ``bin/lody`` to ``bin/lody``; with no
    working directory set, the first would then be resolved on ``PATH`` and could
    run an installed executable instead of the selected local file. A bare name
    such as ``"lody"`` stays a ``PATH`` lookup, matching production. Any value
    with a path separator is made absolute against the current directory, so the
    binding names exactly the file the caller meant.

    ``resolve()`` on the whole path is avoided on purpose: it would follow a
    symlink, replacing the selected name with the target's name in ``argv[0]``.
    A launcher that picks its tool from ``argv[0]`` would then run the wrong
    tool. Only the containing directory is resolved, which removes any ``..``
    segments Cuprum rejects even with ``allow_relative=True``, and the final
    component is kept verbatim. An absolute path with a parent segment is
    normalized the same way.

    Returns
    -------
    str
        The absolute path for an executable that names a file, or the value
        unchanged for a bare name.
    """
    # A bare name (no separator) means a ``PATH`` lookup; anything else names a
    # file and must be anchored. Check the raw string, because ``PurePath``
    # drops a leading ``./``.
    separators = [separator for separator in (os.sep, os.altsep) if separator]
    if not any(separator in executable for separator in separators):
        return executable
    candidate = pathlib.Path(executable)
    # Resolve the directory only, so a symlinked executable keeps its own name
    # while any ``..`` segments are normalized away.
    return str(candidate.parent.resolve() / candidate.name)


def _build(command: Command) -> cuprum.SafeCmd:
    """Build one fixed argument vector from the project catalogue.

    Returns
    -------
    cuprum.SafeCmd
        The catalogued command, ready to run inside :func:`_authorized`.
    """
    return cuprum.sh.make(command.program, catalogue=ISHIBAN_CATALOGUE)(*command.args)


type StderrSink = cabc.Callable[[bytes], cabc.Awaitable[None]]


async def _discard(reader: cuprum.ByteStreamReader, sink: StderrSink | None) -> None:
    """Drain a child's stderr without retaining any of its content.

    For example, a child that writes megabytes of diagnostics can never fill a
    pipe nobody reads. Cuprum applies backpressure to a live stream, so an
    unread stderr would eventually stall the child.

    Parameters
    ----------
    reader : cuprum.ByteStreamReader
        The live stderr reader Cuprum owns for this child.
    sink : StderrSink or None
        Optional bounded classifier for this invocation.
    """
    async for chunk in reader:
        if sink is not None:
            await sink(chunk.data)


@contextlib.asynccontextmanager
async def live_bytes(
    command: Command, *, stdin: bytes = b"", stderr_sink: StderrSink | None = None
) -> cabc.AsyncIterator[cuprum.RunningBytesCommand]:
    """Run one child under Cuprum, exposing live stdout and discarding stderr.

    For example, the catalogue reader consumes ``handle.stdout`` until the first
    complete JSON object and then leaves the block, which terminates the child
    even if it would have lingered. ``stdin`` defaults to an empty payload so the
    child sees end-of-file rather than an inherited terminal.

    A live stream failure before a clean end raises
    :class:`cuprum.LiveStreamError` while ``handle.stdout`` is being read.

    Parameters
    ----------
    command : Command
        The catalogued invocation to run.
    stdin : bytes, default ``b""``
        The complete request payload, or empty for no input.
    stderr_sink : StderrSink or None
        A stream classifier, never a logging callback.

    Yields
    ------
    cuprum.RunningBytesCommand
        The owned handle. Consume ``handle.stdout``; ``handle.stderr`` is already
        being drained. The child is terminated and reaped on every exit path.
    """
    with _authorized(command):
        safe = _build(command)
        async with await safe.start_bytes(
            output=cuprum.RunOutputOptions(capture=False),
            stdin=cuprum.StdinInput(data=stdin),
            context=execution_context(),
        ) as handle:
            drainer = asyncio.create_task(_discard(handle.stderr, stderr_sink))
            on_child = ON_CHILD.get()
            if on_child is not None and handle.pid is not None:
                on_child(handle.pid)
            try:
                yield handle
            finally:
                # Stop draining before Cuprum's teardown releases the queues.
                await cancel_and_reap((drainer,))


async def run_bytes(command: Command, *, read: ByteRead) -> tuple[bytes, int]:
    """Run one child to completion and return bounded stdout with its exit status.

    For example, the ``gh`` GraphQL transport streams its request and decodes the
    response only if the payload stayed within its bound. The stdout read counts
    bytes as they arrive and rejects the first one over the bound, so an oversized
    response stops the child at once with the promised protocol error rather than
    filling a bounded capture and waiting for the deadline.

    Parameters
    ----------
    command : Command
        The catalogued invocation to run.
    read : ByteRead
        The bound, deadline, request payload and overrun message.

    Returns
    -------
    tuple[bytes, int]
        The stdout payload and the child's exit status.

    Raises
    ------
    OutputBoundError
        If stdout exceeds ``read.max_bytes``. The same child would exceed it
        again. A live stdout stream that fails first raises the more general
        ``ProtocolError`` through :func:`stream_failure_guard`.
    """
    # Imported here so this module stays free of the Lody protocol's exceptions
    # at import time while still raising the repository's own error type.
    from ishiban.protocol import OutputBoundError

    chunks = bytearray()
    received = 0
    async with asyncio.timeout(read.deadline_seconds):
        message = "CLI stdout stream failed before the command completed."
        with stream_failure_guard(message):
            async with live_bytes(command, stdin=read.request) as handle:
                async for chunk in handle.stdout:
                    received += len(chunk.data)
                    if received > read.max_bytes:
                        # Leaving the ``live_bytes`` block on this raise tears the
                        # child down, so a stalled over-long response cannot sit
                        # until the deadline.
                        raise OutputBoundError(read.overrun_message)
                    chunks.extend(chunk.data)
                result = await handle.wait()
    return bytes(chunks), result.exit_code
