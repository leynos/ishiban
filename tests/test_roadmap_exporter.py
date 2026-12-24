"""Identify the mapsplice binary and classify its export results."""

import hashlib
import os
import pathlib
import threading
import typing as typ
from unittest import mock

import msgspec
import pytest
from diagnostic_assertions import assert_warning_contract

from ishiban.protocol import ProtocolError
from ishiban.roadmap_exporter import MapspliceExporter
from ishiban.roadmap_resolution import ExporterIdentity

if typ.TYPE_CHECKING:
    from pathlib import Path

    from cmd_mox import CmdMox

    from ishiban.roadmap_resolution import ExportOutcome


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
    identity = await exporter.identity()
    assert identity is not None, "The cmd-mox shim must be on the path."
    return await exporter.export("# Example", identity, directory=tmp_path / "tmp")


class _ExportRun(typ.NamedTuple):
    """Everything that one stubbed export needs."""

    tmp_path: Path
    cmd_mox: CmdMox
    caplog: pytest.LogCaptureFixture


@pytest.fixture
def export_run(
    tmp_path: Path, cmd_mox: CmdMox, caplog: pytest.LogCaptureFixture
) -> _ExportRun:
    """Group the fixtures of a parametrized export test.

    Returns
    -------
    _ExportRun
        The running test's own fixtures.
    """
    return _ExportRun(tmp_path, cmd_mox, caplog)


def _assert_rejection(caplog: pytest.LogCaptureFixture, fields: str) -> None:
    """Require one bounded rejection record without the roadmap or its path."""
    assert_warning_contract(
        caplog,
        [("ishiban.roadmap_exporter", f"Roadmap export rejected {fields}")],
        secrets=["# Example", "roadmap-"],
    )


@pytest.mark.asyncio
async def test_identity_follows_the_binary_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replacing the binary changes its digest; an unchanged one keeps it."""
    monkeypatch.setenv("PATH", str(tmp_path))
    binary = _install(tmp_path, b"#!/bin/sh\necho one\n")
    contents = hashlib.sha256(binary.read_bytes()).hexdigest()
    exporter = MapspliceExporter()
    first = await exporter.identity()
    again = await exporter.identity()
    stat = binary.stat()
    _install(tmp_path, b"#!/bin/sh\necho two\n")
    os.utime(binary, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    replaced = await exporter.identity()
    assert first is not None, "The installed binary must be identified."
    assert replaced is not None, "The replacement must be identified."
    assert first.path == str(binary), "The binary found on the path runs the export."
    assert first == again, "An unchanged binary keeps its digest."
    assert first.sha256 != contents, (
        "A rejection must not survive a reader that supports more versions."
    )
    assert len(first.sha256) == 64, "The digest is a SHA-256 hex string."
    assert replaced.sha256 != first.sha256, "A replaced binary has a new digest."


@pytest.mark.asyncio
async def test_identity_follows_the_reader_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader that supports other versions must not reuse a stored rejection."""
    monkeypatch.setenv("PATH", str(tmp_path))
    _install(tmp_path, b"#!/bin/sh\n")

    async def digest(versions: set[int]) -> str:
        """Identify the binary afresh, because an exporter caches its digest.

        Returns
        -------
        str
            SHA-256 hex digest under the given reader versions.
        """
        monkeypatch.setattr(
            "ishiban.roadmap_exporter.FORMAT_VERSIONS", frozenset(versions)
        )
        identity = await MapspliceExporter().identity()
        assert identity is not None, "The installed binary must be identified."
        return identity.sha256

    first = await digest({2, 3, 4})
    assert await digest({4, 3, 2}) == first, "The same versions keep the digest."
    assert await digest({2, 3, 4, 5}) != first, "A new version changes the digest."


@pytest.mark.asyncio
async def test_missing_binary_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without mapsplice on the path, the reader falls back to Markdown."""
    monkeypatch.setenv("PATH", str(tmp_path))
    assert await MapspliceExporter().identity() is None, (
        "A missing binary has no identity."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    ['{"format_version":1,"phases":[]}', '{"format_version":5,"phases":[]}', "invalid"],
)
async def test_rejected_export_is_final(
    tmp_path: Path, cmd_mox: CmdMox, caplog: pytest.LogCaptureFixture, payload: str
) -> None:
    """An incompatible export is final and leaves no temporary source."""
    cmd_mox.stub("mapsplice").returns(stdout=payload)
    outcome = await _export_through_shim(tmp_path)
    _assert_rejection(caplog, "category=format outcome=final exit_code=0")
    assert outcome.export is None, "Fall back to Markdown."
    assert outcome.is_final, "The same binary would reject the same text again."
    assert not list((tmp_path / "tmp").iterdir()), "Remove the temporary source."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "category"),
    [(FileNotFoundError("absent"), "os"), (ProtocolError("broken pipe"), "stream")],
)
async def test_failed_run_is_transient(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, error: Exception, category: str
) -> None:
    """A run without a complete answer says nothing about the document."""
    with mock.patch("ishiban.roadmap_exporter.run_bytes", side_effect=error):
        outcome = await MapspliceExporter().export(
            "# Example",
            ExporterIdentity("a" * 64, str(tmp_path / "mapsplice")),
            directory=tmp_path / "tmp",
        )
    _assert_rejection(caplog, f"category={category} outcome=transient exit_code=None")
    assert outcome == (None, False), "The next read must run the exporter again."


@pytest.mark.asyncio
async def test_failed_export_is_final_even_with_a_valid_document(
    tmp_path: Path, cmd_mox: CmdMox, caplog: pytest.LogCaptureFixture
) -> None:
    """A non-zero exit is a rejection, whatever the child printed first."""
    cmd_mox.stub("mapsplice").returns(
        stdout='{"format_version":2,"phases":[]}', exit_code=1
    )
    outcome = await _export_through_shim(tmp_path)
    _assert_rejection(caplog, "category=exit outcome=final exit_code=1")
    assert outcome == (None, True), "A failed export must not be served or retried."


@pytest.mark.asyncio
async def test_unreadable_binary_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A binary that cannot be hashed differs from one that is not installed."""
    monkeypatch.setenv("PATH", str(tmp_path))
    _install(tmp_path, b"#!/bin/sh\n")
    denied = PermissionError(str(tmp_path))
    with mock.patch("ishiban.roadmap_exporter._identify", side_effect=denied):
        assert await MapspliceExporter().identity() is None, "Fall back to Markdown."
    assert_warning_contract(
        caplog,
        [
            (
                "ishiban.roadmap_exporter",
                "Roadmap exporter unavailable category=unreadable",
            )
        ],
        secrets=[str(tmp_path)],
    )


class _BoundedChild(typ.NamedTuple):
    """One real child, the deadline it runs under and its expected record."""

    script: bytes
    deadline: float
    fields: str
    exit_code: int | None = None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _BoundedChild(
                b"#!/bin/sh\nexec sleep 30\n",
                0.2,
                "category=deadline outcome=transient",
            ),
            id="slow",
        ),
        pytest.param(
            _BoundedChild(
                b"#!/bin/sh\nexec head -c 65 /dev/zero\n",
                10,
                "category=oversized outcome=final",
            ),
            id="oversized",
        ),
        pytest.param(
            _BoundedChild(
                b"#!/bin/sh\nkill -KILL $$\n",
                10,
                "category=signal outcome=transient",
                exit_code=-9,
            ),
            id="killed",
        ),
    ],
)
async def test_real_child_end_decides_whether_to_retry(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, case: _BoundedChild
) -> None:
    """A slow or killed child may succeed later. Oversized output recurs."""
    binary = _install(tmp_path, case.script)
    with mock.patch("ishiban.roadmap_exporter.MAX_EXPORT_BYTES", 64):
        outcome = await MapspliceExporter(deadline_seconds=case.deadline).export(
            "# Example",
            ExporterIdentity("a" * 64, str(binary)),
            directory=tmp_path / "tmp",
        )
    _assert_rejection(caplog, f"{case.fields} exit_code={case.exit_code}")
    assert outcome == (None, "final" in case.fields), "Retry only a transient failure."
    assert not list((tmp_path / "tmp").iterdir()), "Remove the temporary roadmap."


@pytest.mark.asyncio
async def test_path_probe_runs_off_loop() -> None:
    """Even a negative PATH lookup may touch a slow mount."""
    caller = threading.get_ident()
    threads: list[int] = []

    def missing(_command: str) -> None:
        """Record the probing thread for an absent executable."""
        threads.append(threading.get_ident())

    with mock.patch("ishiban.roadmap_exporter.shutil.which", side_effect=missing):
        assert await MapspliceExporter().identity() is None, "No executable."
    assert threads, "Probe the executable path."
    assert caller not in threads, "Keep PATH checks off the loop."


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "version_json",
    ["[]", "{}", "true", '"3"', "2.0"],
    ids=["list", "object", "bool", "str", "float"],
)
async def test_non_integer_format_version_returns_no_export(
    tmp_path: Path, cmd_mox: CmdMox, version_json: str
) -> None:
    """Reject unhashable or non-integer versions instead of raising TypeError."""
    cmd_mox.stub("mapsplice").returns(
        stdout=f'{{"format_version":{version_json},"phases":[]}}'
    )
    outcome = await _export_through_shim(tmp_path)
    assert outcome == (None, True), "Non-integer versions must return no export."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("holder", "field"),
    [
        (("phases", 0), "entries"),
        (("phases", 0, "steps", 0), "trailing"),
        (("phases", 0, "steps", 0, "tasks", 0), "entries"),
        (("phases", 0, "steps", 0, "tasks", 0, "details", 0), "entries"),
    ],
    ids=["phase", "step", "task", "detail"],
)
async def test_an_uneven_table_is_rejected_with_its_reason(
    export_run: _ExportRun, holder: tuple[str | int, ...], field: str
) -> None:
    """Log why the page falls back to Markdown, since the browser cannot."""
    tmp_path, cmd_mox, caplog = export_run
    document = msgspec.json.decode(V3_EXPORT)
    (task, *_) = document["phases"][0]["steps"][0]["tasks"]
    task["details"].append({"number": None, "title": "Detail", "entries": []})
    node = document
    for key in holder:
        node = node[key]
    table = {"header": ["A", "B"], "rows": [["1", "2"], ["1"]]}
    node[field].append({"key": None, "value": "", "entries": [], "table": table})
    cmd_mox.stub("mapsplice").returns(stdout=msgspec.json.encode(document).decode())
    outcome = await _export_through_shim(tmp_path)
    _assert_rejection(caplog, "category=table_width outcome=final exit_code=0")
    assert outcome == (None, True), "The same binary would write the same table."
