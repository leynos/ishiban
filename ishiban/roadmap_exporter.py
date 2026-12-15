"""Identify and run the local ``mapsplice`` binary for roadmap exports.

The exporter's identity is the SHA-256 of the executable it resolves on the
worker's path, so a cached export is reused only with the binary that made it.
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

from ishiban.commands import MAPSPLICE, ByteRead, Command, run_bytes
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# Version 3 adds an entry ``table`` field; version 2 is otherwise identical, so
# an exporter installed before the bump keeps serving structured roadmaps.
FORMAT_VERSIONS = frozenset({2, 3, 4})
MAX_EXPORT_BYTES = 4 * 1024 * 1024
UNAVAILABLE = "unavailable"
_HASH_CHUNK = 1024 * 1024


class ExportOutcome(typ.NamedTuple):
    """One export attempt, for example ``ExportOutcome(None, is_final=False)``.

    ``is_final`` is false after a timeout or spawn failure, which a later
    attempt with the same binary might not repeat.
    """

    export: dict[str, object] | None
    is_final: bool


@dc.dataclass(frozen=True, slots=True)
class _Fingerprint:
    """File facts that change whenever the binary is replaced."""

    path: str
    inode: int
    size: int
    modified_ns: int


class MapspliceExporter:
    """Run ``mapsplice export`` and name the binary that ran it."""

    def __init__(
        self, command: str = "mapsplice", *, deadline_seconds: float = 10
    ) -> None:
        """Resolve ``command`` on the executable path at each identity check."""
        self._command = command
        self._deadline_seconds = deadline_seconds
        self._known: tuple[_Fingerprint, str] | None = None

    async def identity(self) -> tuple[str, str | None]:
        """Return the binary digest and path, or ``("unavailable", None)``.

        Returns
        -------
        tuple
            SHA-256 hex digest and absolute path of the resolved binary.
        """
        found = shutil.which(self._command)
        if found is None:
            return UNAVAILABLE, None
        try:
            self._known = await asyncio.to_thread(_identify, found, self._known)
        except OSError:
            return UNAVAILABLE, None
        return self._known[1], self._known[0].path

    async def export(
        self, markdown: str, binary: str, directory: pathlib.Path
    ) -> ExportOutcome:
        """Export one roadmap, for example docs/roadmap.md at a commit.

        Returns
        -------
        ExportOutcome
            Version 2, 3 or 4 JSON, or None with whether the rejection is final.
        """
        try:
            with _temporary_source(directory, markdown) as source:
                raw, exit_code = await run_bytes(
                    Command(MAPSPLICE, binary, ("export", "--format", "json", source)),
                    read=ByteRead(
                        MAX_EXPORT_BYTES,
                        self._deadline_seconds,
                        b"",
                        "mapsplice export exceeds its bound.",
                    ),
                )
        except OSError, TimeoutError:
            return ExportOutcome(None, is_final=False)
        except ProtocolError:
            return ExportOutcome(None, is_final=True)
        # The same binary rejects the same roadmap again, so a failed export is
        # final even though it produced no usable document.
        is_exported = exit_code == 0
        export = _supported_export(raw) if is_exported else None
        return ExportOutcome(export, is_final=True)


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
    is_current = result.get("format_version") in FORMAT_VERSIONS
    return result if is_current and isinstance(result.get("phases"), list) else None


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
    """Return the SHA-256 hex digest of one file, read in bounded chunks.

    Returns
    -------
    str
        Lowercase hexadecimal digest.
    """
    digest = hashlib.sha256()
    with pathlib.Path(path).open("rb") as binary:
        while chunk := binary.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()
