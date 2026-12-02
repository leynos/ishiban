"""Apply the complete wheel and sdist release contract to one build.

The member-level rules live in ``scripts/release_dist_archive.py`` and the
browser-asset rules in ``scripts/release_dist_assets.py``; this module joins
them into one inspection that collects every problem before reporting, so a
broken build names all of its faults in one run. ``scripts/release_dist_inspect.py``
owns the command line.

It uses only the Python standard library so the release jobs can run it under
their pinned Python 3.14 without resolving third-party packages.
"""

import tarfile
import typing as typ
import zipfile
import zlib

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

from scripts.release_dist_archive import (
    MIGRATION_FILES,
    PROJECT_NAME,
    Archive,
    DistributionError,
    metadata_name,
    one_archive,
    required,
    sdist_allowlist,
    sdist_files,
    sdist_version,
    unsafe_members,
    wheel_allowlist,
    wheel_files,
    wheel_version,
)
from scripts.release_dist_assets import WEB_DIRECTORY, referenced_assets

#: Failures that mean an archive cannot be read, not that a rule was broken.
_ARCHIVE_READ_ERRORS = (
    EOFError,
    OSError,
    tarfile.TarError,
    UnicodeError,
    zipfile.BadZipFile,
    zlib.error,
)


def _wheel_requirements(version: str) -> tuple[str, ...]:
    """Return every member a conforming wheel must carry.

    Returns
    -------
    tuple[str, ...]
        Required member names relative to the wheel root.
    """
    metadata = f"{PROJECT_NAME}-{version}.dist-info/"
    return (
        f"{PROJECT_NAME}/__init__.py",
        f"{PROJECT_NAME}/cli.py",
        f"{WEB_DIRECTORY}/index.html",
        f"{WEB_DIRECTORY}/app.js",
        f"{WEB_DIRECTORY}/styles.css",
        *(f"{PROJECT_NAME}/{name}" for name in MIGRATION_FILES),
        f"{metadata}METADATA",
        f"{metadata}WHEEL",
        f"{metadata}entry_points.txt",
    )


def _sdist_requirements() -> tuple[str, ...]:
    """Return every member a conforming sdist must carry.

    Returns
    -------
    tuple[str, ...]
        Required member names relative to the sdist root.
    """
    return (
        ".gitignore",
        "PKG-INFO",
        "pyproject.toml",
        "README.md",
        "LICENSE",
        f"{PROJECT_NAME}/__init__.py",
        f"{PROJECT_NAME}/cli.py",
        f"{WEB_DIRECTORY}/index.html",
        f"{WEB_DIRECTORY}/app.js",
        f"{WEB_DIRECTORY}/styles.css",
        *MIGRATION_FILES,
    )


def _member_problems(
    archive: Archive,
    requirements: tuple[str, ...],
    allowlist: cabc.Callable[[Archive], list[str]],
) -> list[str]:
    """Collect every member-level failure for one archive.

    Returns
    -------
    list[str]
        Unsafe, disallowed, missing, and unresolvable members.
    """
    return [
        *unsafe_members(archive),
        *allowlist(archive),
        *required(archive, requirements),
        *referenced_assets(archive),
    ]


def inspect_wheel(path: pathlib.Path) -> tuple[Archive, str]:
    """Apply every wheel rule and return the archive with its version.

    Returns
    -------
    tuple[Archive, str]
        The validated archive and its version.

    Raises
    ------
    DistributionError
        When any wheel rule fails.
    """
    version = wheel_version(path)
    files, names = wheel_files(path)
    archive = Archive(path.name, "", files, names)
    prefix = f"{PROJECT_NAME}-{version}.dist-info/"
    problems = _member_problems(archive, _wheel_requirements(version), wheel_allowlist)
    if metadata_name(archive) != prefix.rstrip("/"):
        problems.append(f"{path.name} has no single {prefix} directory")
    if problems:
        raise DistributionError(problems)
    return archive, version


def inspect_sdist(path: pathlib.Path) -> tuple[Archive, str]:
    """Apply every sdist rule and return the archive with its version.

    Returns
    -------
    tuple[Archive, str]
        The validated archive and its version.

    Raises
    ------
    DistributionError
        When any sdist rule fails.
    """
    version = sdist_version(path)
    files, names, irregular = sdist_files(path)
    root = f"{PROJECT_NAME}-{version}/"
    archive = Archive(path.name, root, files, names, irregular)
    problems = _member_problems(archive, _sdist_requirements(), sdist_allowlist)
    if not all(name.startswith(root) for name in names):
        problems.append(f"{path.name} holds members outside {root}")
    if problems:
        raise DistributionError(problems)
    return archive, version


def _required_archive(
    directory: pathlib.Path, suffix: str, problems: list[str]
) -> pathlib.Path | None:
    """Return the single archive, or record its cardinality failure.

    Returns
    -------
    pathlib.Path | None
        The only matching archive, or ``None`` when its count is wrong.
    """
    try:
        return one_archive(directory, suffix)
    except DistributionError as error:
        problems.extend(error.problems)
        return None


def _inspect_one(
    inspect_archive: cabc.Callable[[pathlib.Path], tuple[Archive, str]],
    path: pathlib.Path | None,
    problems: list[str],
) -> tuple[Archive, str] | None:
    """Inspect one archive, or record every member failure it reports.

    Returns
    -------
    tuple[Archive, str] | None
        The archive and version, or ``None`` when it is absent or invalid.
    """
    if path is not None:
        try:
            return inspect_archive(path)
        except DistributionError as error:
            problems.extend(error.problems)
        except _ARCHIVE_READ_ERRORS as error:
            problems.append(f"{path.name} cannot be read: {error}")
    return None


def inspect(directory: pathlib.Path) -> None:
    """Validate the single wheel and sdist in ``directory``.

    Parameters
    ----------
    directory : pathlib.Path
        Directory holding the built distributions.

    Raises
    ------
    DistributionError
        When a cardinality, membership, safety, or asset-reference rule fails.
    """
    problems: list[str] = []
    wheel = _required_archive(directory, ".whl", problems)
    sdist = _required_archive(directory, ".tar.gz", problems)
    wheel_result = _inspect_one(inspect_wheel, wheel, problems)
    sdist_result = _inspect_one(inspect_sdist, sdist, problems)
    if wheel_result is not None and sdist_result is not None:
        wheel_tag, sdist_tag = wheel_result[1], sdist_result[1]
        if wheel_tag != sdist_tag:
            problems.append(
                f"wheel version {wheel_tag} differs from sdist version {sdist_tag}"
            )
    if problems:
        raise DistributionError(problems)
