"""A real child emits Lody 0.126 warnings independently of healthy stdout."""

import asyncio
import typing as typ

import pytest

from ishiban.lody import observer_lines
from ishiban.lody_admission import ACTIVE, Admission
from ishiban.observer_diagnostics import observer_error_summary

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.asyncio
async def test_room_warning_does_not_disconnect(tmp_path: pathlib.Path) -> None:
    """Only the fixed refusal reaches health, then healthy output continues."""
    child = tmp_path / "lody"
    child.write_text(
        "#!/usr/bin/env python3\n"
        "import sys, time\n"
        "print('[session.observe] [private] rate limited, retrying in 45s: secret',"
        " file=sys.stderr, flush=True)\n"
        "time.sleep(0.3)\n"
        "print('healthy', flush=True)\n",
        encoding="utf-8",
    )
    child.chmod(0o700)
    admission = Admission(tmp_path / "budget")
    with ACTIVE.set(admission):
        await _assert_stream(child)
    assert await admission.apply(lambda state: state.rooms) == 1, (
        "The room refusal is visible after the child exits."
    )
    saved = (admission.directory / "budget.json").read_bytes()
    assert b"private" not in saved, "Do not retain raw identifiers."
    assert b"secret" not in saved, (
        "Neither identifiers nor raw error details reach admission storage."
    )


async def _assert_stream(child: pathlib.Path) -> None:
    """Check delivery of a healthy line after the diagnostic."""
    async with (
        asyncio.timeout(5),
        observer_lines("ws", executable=str(child), max_line_bytes=1024) as lines,
    ):
        summary = observer_error_summary(await anext(lines))
        assert summary == "Lody observer error: Room unavailable (HTTP 429)", (
            "Publish only the sanitized room refusal."
        )
        assert (await anext(lines)).strip() == b"healthy", "Keep following stdout."
