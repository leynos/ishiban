"""Keep the prompt bank as private Markdown files under one operator root.

``BankFiles`` implements the ``BankStore`` port of ``roadmap_bank``. Templates
are ``templates/<name>.md`` and profiles are ``projects/<owner>/<name>.proj.md``.
Reads and writes refuse symbolic links and files over 64 KiB, and a write
replaces its file atomically. ``exclusive`` is a lock within one instance, and
the API worker creates only one. Other programs do not take that lock. The
revision check in ``save_bank`` sees an edit that was finished before the save
read the files. A later edit to the same file is replaced.
"""

import contextlib
import pathlib
import tempfile
import threading
import typing as typ

from ishiban.roadmap_profile import problem

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_MAX_FILE = 65536


class BankFiles:
    """Read and atomically replace one root, for example ``~/.config/ishiban``."""

    def __init__(self, root: pathlib.Path) -> None:
        """Own the lock that serializes changes under this root."""
        self._root = root
        self._lock = threading.Lock()

    @contextlib.contextmanager
    def exclusive(self) -> cabc.Iterator[None]:
        """Hold a revision check and its write together within this instance.

        Yields
        ------
        None
            While this root's lock is held.
        """
        with self._lock:
            yield

    def templates(self) -> cabc.Iterator[tuple[str, str]]:
        """Read stored templates one at a time, so the caller can stop early.

        Yields
        ------
        tuple of str
            Template name and source.
        """
        for path in _directory(self._root, "templates").glob("*.md"):
            yield path.stem, _read(path)

    def profile(self, repository: str) -> str | None:
        """Read the profile for owner/repository, for example leynos/statelet.

        Returns
        -------
        str or None
            The document, or None before the first save.
        """
        path = self._profile_path(repository)
        # A dangling link is not a missing profile, so let the read refuse it.
        return _read(path) if path.exists() or path.is_symlink() else None

    def write_template(self, name: str, source: str) -> None:
        """Store one template whose name the bank has validated."""
        _write(_directory(self._root, "templates") / f"{name}.md", source)

    def write_profile(self, repository: str, source: str) -> None:
        """Store one repository's profile."""
        _write(self._profile_path(repository), source)

    def _profile_path(self, repository: str) -> pathlib.Path:
        """Separate equal project names by owner.

        Returns
        -------
        pathlib.Path
            A file two levels below the root.
        """
        owner, _, name = repository.partition("/")
        projects = _directory(self._root, "projects")
        return _directory(projects, owner) / f"{name}.proj.md"


def _read(path: pathlib.Path) -> str:
    """Read a regular UTF-8 document with a hard size limit.

    Returns
    -------
    str
        The UTF-8 Markdown source.
    """
    if path.is_symlink() or not path.is_file():
        problem("Expected a regular Markdown file.")
    with path.open("rb") as stream:
        data = stream.read(_MAX_FILE + 1)
    if len(data) > _MAX_FILE:
        problem("A configuration file exceeds 64 KiB.")
    return data.decode()


def _directory(parent: pathlib.Path, name: str) -> pathlib.Path:
    """Keep the configuration tree inside the operator-selected root.

    Returns
    -------
    pathlib.Path
        A child of the chosen root.
    """
    path = parent / name
    if path.is_symlink():
        problem("Configuration folders cannot be symbolic links.")
    return path


def _write(path: pathlib.Path, source: str) -> None:
    """Replace a single file after writing its complete content privately."""
    if len(source.encode()) > _MAX_FILE:
        problem("The document exceeds 64 KiB.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as stream:
        stream.write(source.encode())
        stream.close()
        pathlib.Path(stream.name).replace(path)
