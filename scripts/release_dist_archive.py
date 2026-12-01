"""Read distribution archives and enforce member-level safety rules.

This module owns the facts that can be checked from an archive's member names
and bytes alone: the naming contract, the required migration and package
files, the sdist source allowlist, the wheel package allowlist, and the
classes of private or development member that must never travel. The
asset-reference rules live in ``scripts/release_dist_assets.py`` and the
whole-archive orchestration in ``scripts/release_dist_rules.py``.

It uses only the Python standard library so the release jobs can run it under
their pinned Python 3.14 without resolving third-party packages.
"""

import dataclasses as dc
import pathlib
import re
import tarfile
import zipfile

PROJECT_NAME = "ishiban"
MIGRATION_FILES = (
    "migrations/env.py",
    "migrations/script.py.mako",
    "migrations/versions/0001_initial_journal.py",
)
#: ``sdist`` members Hatch always emits and that cannot be excluded.
SDIST_ALWAYS_INCLUDED = (".gitignore", "PKG-INFO", "LICENSE", "README.md")
SDIST_ALLOWED_ROOTS = ("ishiban", "migrations")
#: Directory or file names that must never travel in a distribution.
FORBIDDEN_SEGMENTS = frozenset({
    ".git",
    ".github",
    ".hypothesis",
    ".ishiban",
    ".mypy_cache",
    ".pytest_cache",
    ".venv",
    "__pycache__",
    "docs",
    "node_modules",
    "reference",
    "scripts",
    "src",
    "tests",
})
FORBIDDEN_NAMES = frozenset({
    ".coverage",
    ".env",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".DS_Store",
    "alembic.ini",
    "bun.lock",
    "coverage.xml",
    "credentials.json",
    "id_rsa",
    "package-lock.json",
    "package.json",
    "pnpm-lock.yaml",
    "uv.lock",
    "yarn.lock",
})
FORBIDDEN_SUFFIXES = (".key", ".pem", ".pyc")
WHEEL_NAME = re.compile(
    rf"{PROJECT_NAME}-(?P<version>[A-Za-z0-9_.+!]+)-py3-none-any\.whl"
)
SDIST_NAME = re.compile(rf"{PROJECT_NAME}-(?P<version>[A-Za-z0-9_.+!]+)\.tar\.gz")


class DistributionError(Exception):
    """One or more release-distribution rules were violated.

    Parameters
    ----------
    problems : list[str]
        Human-readable failures, each naming the archive member at fault.
    """

    def __init__(self, problems: list[str]) -> None:
        """Store the complete problem list for one annotation per failure."""
        super().__init__("\n".join(problems))
        self.problems = tuple(problems)


@dc.dataclass(frozen=True, slots=True)
class Archive:
    """One distribution archive's label, root prefix, and file contents."""

    label: str
    prefix: str
    files: dict[str, bytes]
    names: tuple[str, ...]
    irregular: tuple[str, ...] = ()


def safe_name(name: str) -> bool:
    """Return whether an archive member path is relative and traversal-free.

    Returns
    -------
    bool
        Whether the name is non-empty, relative, and free of traversal.
    """
    if not name or "\\" in name:
        return False
    if name.startswith("/"):
        return False
    return ".." not in pathlib.PurePosixPath(name).parts


def forbidden(name: str) -> bool:
    """Return whether any segment, basename or suffix marks a member forbidden.

    Returns
    -------
    bool
        Whether the member belongs to a forbidden class.
    """
    path = pathlib.PurePosixPath(name)
    if any(segment in FORBIDDEN_SEGMENTS for segment in path.parts):
        return True
    return path.name in FORBIDDEN_NAMES or path.name.endswith(FORBIDDEN_SUFFIXES)


def wheel_files(path: pathlib.Path) -> tuple[dict[str, bytes], tuple[str, ...]]:
    """Read one wheel's members and detect archive corruption.

    Returns
    -------
    tuple[dict[str, bytes], tuple[str, ...]]
        Member contents and names in archive order.
    """
    with zipfile.ZipFile(path) as wheel:
        names = tuple(info.filename for info in wheel.infolist() if not info.is_dir())
        files = {name: wheel.read(name) for name in names}
    return files, names


def sdist_files(
    path: pathlib.Path,
) -> tuple[dict[str, bytes], tuple[str, ...], tuple[str, ...]]:
    """Read one sdist's members and detect archive corruption.

    Returns
    -------
    tuple[dict[str, bytes], tuple[str, ...], tuple[str, ...]]
        Regular-file contents, every non-directory member name, and the names
        of symlink or other non-regular members in archive order.
    """
    with tarfile.open(path, mode="r:gz") as sdist:
        members = [member for member in sdist.getmembers() if not member.isdir()]
        names = tuple(member.name for member in members)
        files = {}
        irregular = []
        for member in members:
            if not member.isfile():
                irregular.append(member.name)
                continue
            extracted = sdist.extractfile(member)
            if extracted is not None:
                files[member.name] = extracted.read()
    return files, names, tuple(irregular)


def one_archive(directory: pathlib.Path, suffix: str) -> pathlib.Path:
    """Return the single archive with ``suffix`` or report the cardinality.

    Returns
    -------
    pathlib.Path
        The only matching archive.

    Raises
    ------
    DistributionError
        When the directory holds zero or several matching archives.
    """
    matches = sorted(directory.glob(f"*{suffix}"))
    if len(matches) != 1:
        message = f"expected exactly one *{suffix} in {directory}, found {len(matches)}"
        raise DistributionError([message])
    return matches[0]


def _version(pattern: re.Pattern[str], path: pathlib.Path, kind: str) -> str:
    """Return the version encoded in one distribution filename.

    Returns
    -------
    str
        The version embedded in the distribution filename.

    Raises
    ------
    DistributionError
        When the filename does not follow the project's naming contract.
    """
    match = pattern.fullmatch(path.name)
    if match is None:
        message = f"{path.name} is not a {PROJECT_NAME} {kind} filename"
        raise DistributionError([message])
    return match.group("version")


def wheel_version(path: pathlib.Path) -> str:
    """Return the version a wheel filename declares.

    Returns
    -------
    str
        The version embedded in the wheel filename.
    """
    return _version(WHEEL_NAME, path, "wheel")


def sdist_version(path: pathlib.Path) -> str:
    """Return the version an sdist filename declares.

    Returns
    -------
    str
        The version embedded in the sdist filename.
    """
    return _version(SDIST_NAME, path, "sdist")


def required(archive: Archive, names: tuple[str, ...]) -> list[str]:
    """Describe every required member absent from ``archive``.

    Returns
    -------
    list[str]
        One message per missing member.
    """
    return [
        f"{archive.label} is missing {name}"
        for name in names
        if f"{archive.prefix}{name}" not in archive.files
    ]


def unsafe_members(archive: Archive) -> list[str]:
    """Describe every unsafe or forbidden member name.

    Returns
    -------
    list[str]
        One message per unsafe or forbidden member.
    """
    problems = []
    for name in archive.names:
        if not safe_name(name):
            problems.append(f"{archive.label} has an unsafe member {name!r}")
        elif forbidden(name):
            problems.append(f"{archive.label} ships forbidden member {name}")
    problems.extend(
        f"{archive.label} has a non-regular member {name}" for name in archive.irregular
    )
    return problems


def wheel_allowlist(archive: Archive) -> list[str]:
    """Reject every wheel member outside the package or its metadata.

    Returns
    -------
    list[str]
        One message per unexpected member.
    """
    package = f"{PROJECT_NAME}/"
    return [
        f"{archive.label} ships unexpected member {name}"
        for name in archive.names
        if not (name.startswith(package) or ".dist-info/" in name)
    ]


def sdist_allowlist(archive: Archive) -> list[str]:
    """Reject every sdist member outside the reviewed source allowlist.

    Returns
    -------
    list[str]
        One message per unexpected member.
    """
    problems = []
    for name in archive.names:
        relative = name.removeprefix(archive.prefix)
        allowed = (
            relative in SDIST_ALWAYS_INCLUDED
            or relative == "pyproject.toml"
            or relative.split("/", 1)[0] in SDIST_ALLOWED_ROOTS
        )
        if not allowed:
            problems.append(f"{archive.label} ships unexpected member {name}")
    return problems


def metadata_name(archive: Archive) -> str | None:
    """Return the wheel's single dist-info directory name, if there is one.

    Returns
    -------
    str | None
        The dist-info directory name, or ``None`` when the count is not one.
    """
    names = {
        name.split("/", 1)[0]
        for name in archive.names
        if name.split("/", 1)[0].endswith(".dist-info")
    }
    return names.pop() if len(names) == 1 else None
