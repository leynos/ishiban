"""Exercise the Cuprum binding adapter's executable resolution rules.

The boundary tests cover real child lifecycles; these cover the small mapping
between a caller's executable string and what Cuprum binds, plus the forwarding
of a binding-validation failure to a waiting observer consumer.
"""

import pathlib

import msgspec
import pytest
from lody_process_support import create_fake_lody

from ishiban import lody
from ishiban.commands import _anchored_executable
from ishiban.lody_observer import observer_lines
from ishiban.protocol import ProtocolError


def test_anchored_executable_preserves_path_lookup_and_local_paths() -> None:
    """A bare name stays a PATH lookup; an explicit relative path is anchored."""
    cwd = pathlib.Path.cwd()
    cases = {
        # A bare name and an absolute path are unchanged.
        "lody": "lody",
        "/usr/bin/lody": "/usr/bin/lody",
        # A path with a separator resolves to the working-directory file, so a
        # later spawn names exactly that file rather than a PATH match.
        "./lody": cwd / "lody",
        "bin/lody": cwd / "bin" / "lody",
    }
    results = {value: _anchored_executable(value) for value in cases}
    assert results == {value: str(expected) for value, expected in cases.items()}, (
        "Bare names stay PATH lookups; explicit relative paths are anchored."
    )


@pytest.mark.asyncio
async def _collect_observer_lines(
    executable: str, *, max_line_bytes: int
) -> list[bytes]:
    """Read one observer stream to its end and return every line.

    Returns
    -------
    list of bytes
        Complete lines, terminator included, in arrival order.
    """
    received: list[bytes] = []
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
    from ishiban.commands import GH, ByteRead, Command, run_bytes
    from ishiban.protocol import ProtocolError

    executable, _ = create_fake_lody(tmp_path, f"payload = 'z' * {size}")
    read = ByteRead(1024, 10.0, b"", "CLI response exceeds its bound.")
    command = Command(GH, str(executable), ())
    if is_accepted:
        output, code = await run_bytes(command, read=read)
        assert output == b"z" * size, "A payload at the bound is returned whole."
        assert code == 0, "A payload at the bound completes with a zero exit."
    else:
        with pytest.raises(ProtocolError, match="exceeds its bound"):
            await run_bytes(command, read=read)
