"""Exercise the Cuprum binding adapter's executable resolution rules.

The boundary tests cover real child lifecycles; these cover the small mapping
between a caller's executable string and what Cuprum binds, plus the forwarding
of a binding-validation failure to a waiting observer consumer.
"""

import asyncio
import pathlib
import types

import cuprum
import msgspec
import pytest
from lody_process_support import create_fake_lody

from ishiban import commands, lody, lody_observer
from ishiban.commands import GH, ByteRead, Command, _anchored_executable, run_bytes
from ishiban.lody_observer import observer_lines
from ishiban.protocol import OutputBoundError, ProtocolError


def test_anchored_executable_preserves_path_lookup_and_local_paths() -> None:
    """A bare name stays a PATH lookup; an explicit relative path is anchored."""
    cwd = pathlib.Path.cwd()
    cases = {
        # A bare name is an unchanged PATH lookup; an absolute path with no
        # parent segment is returned as is.
        "lody": "lody",
        "/usr/bin/lody": "/usr/bin/lody",
        # A path with a separator resolves to the working-directory file, so a
        # later spawn names exactly that file rather than a PATH match.
        "./lody": cwd / "lody",
        "bin/lody": cwd / "bin" / "lody",
        # A parent segment is resolved away without following the final
        # component, because Cuprum rejects any binding containing ``..``.
        "../bin/lody": cwd.parent / "bin" / "lody",
        "bin/../lody": cwd / "lody",
        # An absolute path with a parent segment is normalized the same way.
        "/usr/bin/../bin/lody": pathlib.Path("/usr/bin/lody"),
    }
    results = {value: _anchored_executable(value) for value in cases}
    assert results == {value: str(expected) for value, expected in cases.items()}, (
        "Bare names stay PATH lookups; explicit relative paths are anchored."
    )
    assert ".." not in results["../bin/lody"], (
        "An anchored executable must not keep a parent segment Cuprum rejects."
    )


# A failed publisher that never marks its stream leaves the consumer waiting.
# Bounding collection turns that regression into a reported failure, not a hung
# suite.
COLLECTION_TIMEOUT_SECONDS = 10.0


async def _collect_observer_lines(
    executable: str, *, max_line_bytes: int
) -> list[bytes]:
    """Read one observer stream to its end and return every line.

    Returns
    -------
    list of bytes
        Complete lines, terminator included, in arrival order.

    Collection is bounded, so a stream that never reaches a terminal marker
    raises ``TimeoutError`` and fails the test instead of hanging it.
    """
    received: list[bytes] = []
    async with asyncio.timeout(COLLECTION_TIMEOUT_SECONDS):
        async with observer_lines(
            "leynos", executable=executable, max_line_bytes=max_line_bytes
        ) as lines:
            received.extend([line async for line in lines])
    return received


@pytest.mark.asyncio
async def test_observer_forwards_binding_failure_to_consumer() -> None:
    """An invalid executable binding surfaces as ProtocolError, not a hung wait."""
    # A NUL byte is rejected by Cuprum's binding validation before any child
    # starts; the consumer must still receive a failure rather than wait for a
    # marker that will never come.
    with pytest.raises(ProtocolError, match="could not be started"):
        await _collect_observer_lines("\x00", max_line_bytes=1024)


@pytest.mark.asyncio
async def test_observer_overlong_line_keeps_its_own_message(
    tmp_path: pathlib.Path,
) -> None:
    """An over-long line reports its size bound through the publisher.

    ``ProtocolError`` is a ``ValueError``; the publisher must catch it before the
    broader ``ValueError`` clause, or the specific bound message would be
    replaced by the generic start-failure diagnostic. Driving a real child that
    emits an over-long line exercises that translation, not only the buffer.
    """
    executable, _ = create_fake_lody(tmp_path, "payload = 'x' * 64")
    with pytest.raises(ProtocolError, match="one-megabyte limit"):
        await _collect_observer_lines(str(executable), max_line_bytes=8)


@pytest.mark.asyncio
async def test_observer_delivers_a_final_record_without_trailing_newline(
    tmp_path: pathlib.Path,
) -> None:
    """A complete final record with no trailing newline is not dropped.

    JSON Lines permits an unterminated last line; the publisher must deliver it
    before the terminal marker so the collector ingests the final event.
    """
    # create_fake_lody writes ``payload`` with no trailing newline.
    executable, _ = create_fake_lody(tmp_path, "payload = 'final-record'")
    received = await _collect_observer_lines(str(executable), max_line_bytes=1024)
    assert received == [b"final-record"], (
        "The final unterminated record must reach the consumer."
    )


@pytest.mark.asyncio
async def test_read_json_object_excludes_trailing_output_in_one_chunk(
    tmp_path: pathlib.Path,
) -> None:
    """A trailing flood in the same write cannot leak past the closing brace.

    The reader returns only through the root object's closing delimiter, so a
    later decode never sees the trailing bytes as part of the object.
    """
    body = msgspec.json.encode({"ok": True, "value": "x" * 64}).decode()
    executable, _ = create_fake_lody(
        tmp_path,
        # One write: the object, then a flood with no intervening flush, so the
        # parent may observe both in a single chunk.
        f"payload = {body!r} + '\\n' + 'y' * 4096",
        linger_after_output=5,
    )
    data = await lody.read_json_object(
        ("session", "list", "--json"),
        executable=str(executable),
        limits=lody.ReadLimits(1_048_576, 10.0),
    )
    assert data == body.encode(), "Only the JSON object through its brace is returned."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "is_accepted"),
    [(1024, True), (1025, False)],
    ids=["at-bound", "one-over"],
)
async def test_run_bytes_accepts_exactly_the_bound_and_rejects_one_over(
    tmp_path: pathlib.Path, *, size: int, is_accepted: bool
) -> None:
    """The complete-capture bound accepts its limit and rejects one more byte."""
    executable, _ = create_fake_lody(tmp_path, f"payload = 'z' * {size}")
    read = ByteRead(1024, 10.0, b"", "CLI response exceeds its bound.")
    command = Command(GH, str(executable), ())
    if is_accepted:
        output, code = await run_bytes(command, read=read)
        assert output == b"z" * size, "A payload at the bound is returned whole."
        assert code == 0, "A payload at the bound completes with a zero exit."
    else:
        with pytest.raises(OutputBoundError, match="exceeds its bound"):
            await run_bytes(command, read=read)


class _EmptyStdout:
    """A stdout reader that ends immediately, delivering no chunks."""

    def __aiter__(self) -> _EmptyStdout:
        """Return self; the reader is its own async iterator.

        Returns
        -------
        _EmptyStdout
            This reader.
        """
        return self

    async def __anext__(self) -> cuprum.ByteChunk:
        """End the stream at once.

        Raises
        ------
        StopAsyncIteration
            Always, because there is no output.
        """
        raise StopAsyncIteration


class _IdleHandle:
    """A live handle whose stdout ends at once, so teardown is the failure point."""

    def __init__(self) -> None:
        """Create the idle stdout reader and a zero exit status."""
        self.stdout = _EmptyStdout()

    async def wait(self) -> types.SimpleNamespace:
        """Report an already-finished child.

        Returns
        -------
        types.SimpleNamespace
            A stand-in result whose exit status is zero.
        """
        return types.SimpleNamespace(exit_code=0)


class _LateStreamFailure:
    """Stand in for ``live_bytes`` when the child's stdout stream fails late.

    The failure is raised as the block exits, after the stream already ended.
    That is the teardown-time shape the adapter must translate, not only a
    failure raised inside the read loop.
    """

    async def __aenter__(self) -> _IdleHandle:
        """Hand back the idle handle.

        Returns
        -------
        _IdleHandle
            A handle with no output and an immediate clean wait.
        """
        return _IdleHandle()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: types.TracebackType | None,
    ) -> None:
        """Fail the stream on a clean exit, letting any body failure stand.

        Raises
        ------
        cuprum.LiveStreamError
            When the body left without raising, as a real teardown failure does.
        """
        del exc, traceback
        if exc_type is None:
            raise cuprum.LiveStreamError(cuprum.EchoStream.STDOUT)


def _failing_at_exit(
    _command: Command,
    *,
    stdin: bytes = b"",
    stderr_sink: commands.StderrSink | None = None,
) -> _LateStreamFailure:
    """Return the late-failure stand-in for one ``live_bytes`` call.

    Returns
    -------
    _LateStreamFailure
        The context manager that fails only as it exits.
    """
    del stdin, stderr_sink
    return _LateStreamFailure()


@pytest.mark.asyncio
async def test_run_bytes_translates_a_late_live_stream_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stdout stream failure becomes ProtocolError, preserving partial results.

    Callers such as the GitHub transport catch ``ProtocolError`` to mark one
    batch unavailable. ``LiveStreamError`` is a ``RuntimeError``, so letting it
    escape would abort the whole refresh instead of keeping earlier batches.
    """
    monkeypatch.setattr(commands, "live_bytes", _failing_at_exit)
    read = ByteRead(1024, 10.0, b"", "CLI response exceeds its bound.")
    with pytest.raises(ProtocolError, match="stdout stream failed"):
        await run_bytes(Command(GH, "gh", ()), read=read)


class _UnexpectedPumpError(RuntimeError):
    """A stream failure no adapter handler names specifically.

    It stands in for an unexpected Cuprum error or one raised during teardown,
    which the publisher must still translate to a terminal marker rather than
    ending the pump silently.
    """


class _RaisingAtEnter:
    """Fail while entering the ``live_bytes`` block, before any child exists.

    An unexpected failure at entry has no stream and no handle to report
    through, which is exactly the shape the publisher must still mark.
    """

    async def __aenter__(self) -> object:
        """Raise the unexpected failure instead of returning a handle.

        Raises
        ------
        _UnexpectedPumpError
            Always.
        """
        raise _UnexpectedPumpError

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: types.TracebackType | None,
    ) -> None:
        """Acknowledge the block's exit; entry never succeeded."""
        del exc_type, exc, traceback


def _raising_at_enter(_command: Command, *, stdin: bytes = b"") -> _RaisingAtEnter:
    """Return the entry-failing stand-in for one ``live_bytes`` call.

    Returns
    -------
    _RaisingAtEnter
        A context manager whose entry always raises.
    """
    del stdin
    return _RaisingAtEnter()


@pytest.mark.asyncio
async def test_observer_publishes_a_marker_for_an_unexpected_pump_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any pump failure must still leave a terminal marker for the consumer.

    A consumer waits on the queue until it sees a line, a ``ProtocolError`` or
    the terminal ``None``. If an unexpected exception ended the pump without
    one, the collector would wait forever and never reconnect.
    """
    monkeypatch.setattr(lody_observer, "live_bytes", _raising_at_enter)
    with pytest.raises(ProtocolError, match="failed unexpectedly"):
        await _collect_observer_lines("lody", max_line_bytes=1024)
