"""Exercise the Cuprum binding adapter's executable resolution rules.

The boundary tests cover real child lifecycles; these cover the small mapping
between a caller's executable string and what Cuprum binds, plus the forwarding
of a binding-validation failure to a waiting observer consumer.
"""

import pathlib

import pytest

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
async def test_observer_forwards_binding_failure_to_consumer() -> None:
    """An invalid executable binding surfaces as ProtocolError, not a hung wait."""
    # A NUL byte is rejected by Cuprum's binding validation before any child
    # starts; the consumer must still receive a failure rather than wait for a
    # marker that will never come.
    invalid_executable = "\x00"

    async def consume() -> None:
        """Read the observer stream until it raises its binding failure."""
        async with observer_lines(
            "leynos", executable=invalid_executable, max_line_bytes=1024
        ) as lines:
            async for _line in lines:
                pass

    with pytest.raises(ProtocolError, match="could not be started"):
        await consume()


def test_observer_overlong_line_keeps_its_own_message() -> None:
    """An over-long line reports its size bound, not the generic start failure.

    ``ProtocolError`` is a ``ValueError``; the publisher must catch it before the
    broader ``ValueError`` clause, or the specific bound message would be lost.
    """
    from ishiban.lody_observer import _LineBuffer

    buffer = _LineBuffer(max_line_bytes=8)
    with pytest.raises(ProtocolError, match="one-megabyte limit"):
        list(buffer.feed(b"x" * 9))
