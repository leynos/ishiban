"""Identify and run the local ``mapsplice`` binary for roadmap exports.

The exporter identity hashes both supported reader versions and binary content.
Reuse is limited to roadmap reads; other command adapters keep their own
process boundaries.
"""

import asyncio
import contextlib
import dataclasses as dc
import hashlib
import pathlib
import shutil
import tempfile
import typing as typ

import msgspec

from ishiban import diagnostics
from ishiban.commands import MAPSPLICE, ByteRead, Command, run_bytes
from ishiban.protocol import OutputBoundError, ProtocolError
from ishiban.roadmap_resolution import ExporterIdentity, ExportOutcome

if typ.TYPE_CHECKING:
    import collections.abc as cabc

LOGGER = diagnostics.get_logger(__name__)

# Version 3 adds an entry ``table`` field; version 2 is otherwise identical, so
# an exporter installed before the bump keeps serving structured roadmaps.
FORMAT_VERSIONS = frozenset({2, 3, 4})
MAX_EXPORT_BYTES = 4 * 1024 * 1024
_HASH_CHUNK = 1024 * 1024


@dc.dataclass(frozen=True, slots=True)
class _Fingerprint:
    """File facts that change whenever the binary is replaced."""

    path: str
    inode: int
    size: int
    modified_ns: int


class RoadmapExporter(typ.Protocol):
    """Turn roadmap text into an export, for example with ``mapsplice``."""

    async def identity(self) -> ExporterIdentity | None:
        """Return the binary that would run, or None when there is none to use."""
        ...

    async def export(
        self, markdown: str, identity: ExporterIdentity, *, directory: pathlib.Path
    ) -> ExportOutcome:
        """Export one document, keeping temporary files under ``directory``."""
        ...


class MapspliceExporter:
    """Run ``mapsplice export`` and name the binary that ran it."""

    def __init__(
        self, command: str = "mapsplice", *, deadline_seconds: float = 10
    ) -> None:
        """Resolve ``command`` on the executable path at each identity check."""
        self._command = command
        self._deadline_seconds = deadline_seconds
        self._known: tuple[_Fingerprint, str] | None = None

    async def identity(self) -> ExporterIdentity | None:
        """Return the binary that would run, or None when there is none to use.

        Returns
        -------
        ExporterIdentity or None
            SHA-256 hex digest and absolute path of the resolved binary.
        """
        found = await asyncio.to_thread(lambda: shutil.which(self._command))
        if found is None:
            return None
        try:
            self._known = await asyncio.to_thread(_identify, found, self._known)
        except OSError:
            LOGGER.warning("Roadmap exporter unavailable category=unreadable")
            return None
        return ExporterIdentity(self._known[1], self._known[0].path)

    async def export(
        self, markdown: str, identity: ExporterIdentity, *, directory: pathlib.Path
    ) -> ExportOutcome:
        """Export one roadmap, for example docs/roadmap.md at a commit.

        Returns
        -------
        ExportOutcome
            Version 2, 3 or 4 JSON, or None with whether the rejection is final.
        """
        try:
            with _temporary_source(directory, markdown) as source:
                arguments = ("export", "--format", "json", source)
                raw, exit_code = await run_bytes(
                    Command(MAPSPLICE, identity.path, arguments),
                    read=ByteRead(
                        MAX_EXPORT_BYTES,
                        self._deadline_seconds,
                        b"",
                        "mapsplice export exceeds its bound.",
                    ),
                )
        except (TimeoutError, OSError, ProtocolError) as error:
            return _rejected(
                _category(error), is_final=isinstance(error, OutputBoundError)
            )
        # A negative code names the signal that ended the child, for example -9
        # when memory ran out. That says nothing about the document.
        if exit_code < 0:
            return _rejected("signal", is_final=False, exit_code=exit_code)
        # The same binary rejects the same roadmap again, so a failed export is
        # final even though it produced no usable document.
        if exit_code != 0:
            return _rejected("exit", is_final=True, exit_code=exit_code)
        export = _supported_export(raw)
        if export is None:
            return _rejected("format", is_final=True, exit_code=exit_code)
        # The browser refuses the whole document for one uneven table, and it
        # cannot report why. Reject it here, where an operator can see it.
        if _has_uneven_table(export):
            return _rejected("table_width", is_final=True, exit_code=exit_code)
        LOGGER.debug("Roadmap export outcome=success")
        return ExportOutcome(export, is_final=True)


def _category(error: Exception) -> str:
    """Name why a run ended without an exit status, for example ``deadline``.

    Returns
    -------
    str
        ``oversized``, ``stream``, ``deadline`` or ``os``.
    """
    match error:
        case OutputBoundError():
            return "oversized"
        case ProtocolError():
            return "stream"
        case TimeoutError():
            return "deadline"
        case _:
            return "os"


def _rejected(
    category: str, *, is_final: bool, exit_code: int | None = None
) -> ExportOutcome:
    """Record why no structured export exists, without any roadmap text.

    Returns
    -------
    ExportOutcome
        An empty outcome with the given finality.
    """
    LOGGER.warning(
        f"Roadmap export rejected category={category} "
        f"outcome={'final' if is_final else 'transient'} exit_code={exit_code}",
    )
    return ExportOutcome(None, is_final=is_final)


def _supported_export(raw: bytes) -> dict[str, object] | None:
    """Return a format version 2, 3 or 4 export, or None for any other document.

    Returns
    -------
    dict or None
        Decoded export with a phase list.
    """
    try:
        result = msgspec.json.decode(raw, type=dict[str, object])
    except msgspec.DecodeError:
        return None
    version = result.get("format_version")
    is_current = (
        isinstance(version, int)
        and not isinstance(version, bool)
        and version in FORMAT_VERSIONS
    )
    return result if is_current and isinstance(result.get("phases"), list) else None


def _has_uneven_table(node: object) -> bool:
    """Look for a table whose rows and header differ in length, at any depth.

    Returns
    -------
    bool
        For example, True for header ``["A", "B"]`` with the row ``["1"]``.
    """
    match node:
        case {"header": list() as header, "rows": list() as rows}:
            return any(isinstance(r, list) and len(r) != len(header) for r in rows)
        case dict():
            return any(map(_has_uneven_table, node.values()))
        case list():
            return any(map(_has_uneven_table, node))
        case _:
            return False


def _identify(
    found: str, known: tuple[_Fingerprint, str] | None
) -> tuple[_Fingerprint, str]:
    """Fingerprint the binary and hash it again only if it has changed.

    The name found on the path is kept, so a symlinked install keeps its
    ``argv[0]``; ``stat`` and the hash follow the link to the bytes that run.

    Returns
    -------
    tuple
        Current fingerprint and SHA-256 hex digest.
    """
    path = str(pathlib.Path(found).absolute())
    stat = pathlib.Path(path).stat()
    fingerprint = _Fingerprint(path, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    if known is not None and known[0] == fingerprint:
        return known
    return fingerprint, _sha256_file(path)


@contextlib.contextmanager
def _temporary_source(directory: pathlib.Path, markdown: str) -> cabc.Iterator[str]:
    """Yield a private Markdown file that is removed on every exit path.

    Yields
    ------
    str
        Path of the temporary roadmap source.
    """
    directory.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, suffix=".md") as source:
        source.write(markdown.encode())
        source.flush()
        yield source.name


def _sha256_file(path: str) -> str:
    """Return the SHA-256 hex digest of the reader versions and executable.

    Returns
    -------
    str
        Lowercase hexadecimal digest.
    """
    # A previous reader may have rejected a valid export from this binary.
    digest = hashlib.sha256(msgspec.json.encode(sorted(FORMAT_VERSIONS)))
    with pathlib.Path(path).open("rb") as binary:
        while chunk := binary.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()
