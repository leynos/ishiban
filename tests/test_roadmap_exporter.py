"""Identify the mapsplice binary and classify its export results."""

import hashlib
import os
import pathlib
import typing as typ

import msgspec
import pytest

from ishiban.roadmap_exporter import UNAVAILABLE, ExportOutcome, MapspliceExporter

if typ.TYPE_CHECKING:
    from pathlib import Path

    from cmd_mox import CmdMox


def _install(directory: Path, contents: bytes) -> Path:
    """Write an executable named mapsplice into ``directory``.

    Returns
    -------
    Path
        The executable's path.
    """
    binary = directory / "mapsplice"
    binary.write_bytes(contents)
    binary.chmod(0o755)
    return binary


async def _export_through_shim(tmp_path: Path) -> ExportOutcome:
    """Export one roadmap through the ``mapsplice`` shim cmd-mox put on the path.

    Returns
    -------
    ExportOutcome
        The exporter's classification of the stubbed response.
    """
    exporter = MapspliceExporter()
    _, binary = await exporter.identity()
    assert binary is not None, "The cmd-mox shim must be on the path."
    return await exporter.export("# Example", binary, tmp_path / "tmp")


@pytest.mark.asyncio
async def test_identity_follows_the_binary_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replacing the binary changes its digest; an unchanged one keeps it."""
    monkeypatch.setenv("PATH", str(tmp_path))
    binary = _install(tmp_path, b"#!/bin/sh\necho one\n")
    exporter = MapspliceExporter()
    first, path = await exporter.identity()
    assert first != hashlib.sha256(binary.read_bytes()).hexdigest(), (
        "A v3-only rejection must not survive a reader upgrade."
    )
    again, _ = await exporter.identity()
    stat = binary.stat()
    _install(tmp_path, b"#!/bin/sh\necho two\n")
    os.utime(binary, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    replaced, _ = await exporter.identity()
    assert path == str(binary), "The binary found on the path runs the export."
    assert first == again, "An unchanged binary keeps its digest."
    assert len(first) == 64, "The digest is a SHA-256 hex string."
    assert replaced != first, "A replaced binary has a new digest."


@pytest.mark.asyncio
async def test_missing_binary_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without mapsplice on the path, the reader falls back to Markdown."""
    monkeypatch.setenv("PATH", str(tmp_path))
    assert await MapspliceExporter().identity() == (UNAVAILABLE, None), (
        "A missing binary has no digest and no path."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    ['{"format_version":1,"phases":[]}', '{"format_version":5,"phases":[]}', "invalid"],
)
async def test_rejected_export_is_final(
    tmp_path: Path, cmd_mox: CmdMox, payload: str
) -> None:
    """An incompatible export is final and leaves no temporary source."""
    cmd_mox.stub("mapsplice").returns(stdout=payload)
    outcome = await _export_through_shim(tmp_path)
    assert outcome.export is None, "Fall back to Markdown."
    assert outcome.is_final, "The same binary would reject the same text again."
    assert not list((tmp_path / "tmp").iterdir()), "Remove the temporary source."


@pytest.mark.asyncio
async def test_spawn_failure_is_transient(tmp_path: Path) -> None:
    """A binary that cannot start may succeed later, so it is not final."""
    outcome = await MapspliceExporter().export(
        "# Example", str(tmp_path / "absent"), tmp_path / "tmp"
    )
    assert outcome == (None, False), "A spawn failure must be retried later."


@pytest.mark.asyncio
async def test_failed_export_is_final_even_with_a_valid_document(
    tmp_path: Path, cmd_mox: CmdMox
) -> None:
    """A non-zero exit is a rejection, whatever the child printed first."""
    cmd_mox.stub("mapsplice").returns(
        stdout='{"format_version":2,"phases":[]}', exit_code=1
    )
    outcome = await _export_through_shim(tmp_path)
    assert outcome == (None, True), "A failed export must not be served or retried."


V3_EXPORT = (
    pathlib.Path(__file__).parent / "fixtures" / "mapsplice-export-v3.json"
).read_text(encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    ['{"format_version":2,"phases":[]}', V3_EXPORT, '{"format_version":4,"phases":[]}'],
    ids=["v2", "v3", "v4"],
)
async def test_supported_export_versions_are_served(
    tmp_path: Path, cmd_mox: CmdMox, payload: str
) -> None:
    """Version 3 adds entry tables; an exporter still on version 2 keeps working."""
    cmd_mox.stub("mapsplice").returns(stdout=payload)
    outcome = await _export_through_shim(tmp_path)
    assert outcome.is_final, "A successful export is stored for this binary."
    assert outcome.export == msgspec.json.decode(payload), "Serve the export whole."
