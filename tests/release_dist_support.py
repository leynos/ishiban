"""Build synthetic release distributions for the packaging-contract tests.

The builders keep archive construction out of the test module, so each test
reads as one contract rather than as ZIP or tar plumbing.
"""

import io
import tarfile
import typing as typ
import zipfile

import pytest

from scripts import release_dist_inspect as inspector
from scripts.release_dist_archive import MIGRATION_FILES
from scripts.release_package_files import PACKAGE_SOURCE_FILES

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

VERSION = "0.1.0"
WHEEL_NAME = f"ishiban-{VERSION}-py3-none-any.whl"
SDIST_NAME = f"ishiban-{VERSION}.tar.gz"
ROOT = f"ishiban-{VERSION}/"
HTML = (
    b'<link href="/styles.css"><link rel="icon" href="/favicon.ico">'
    b'<link rel="icon" href="/favicon.png"><script src="/app.js"></script>'
)
CSS = b"body { color: red; }"


def web(files: cabc.Mapping[str, bytes] | None = None) -> dict[str, bytes]:
    """Return the six production assets, optionally replacing their bytes.

    Parameters
    ----------
    files : collections.abc.Mapping[str, bytes] | None, optional
        Replacement bytes keyed by asset name.

    Returns
    -------
    dict[str, bytes]
        The six asset names and their bytes.
    """
    return {
        "index.html": HTML,
        "app.js": b"export {};",
        "styles.css": CSS,
        "favicon.ico": b"fixture-ico",
        "favicon.png": b"fixture-png",
        "coderabbit-rabbit.svg": b"<svg></svg>",
        **(files or {}),
    }


def web_entries(prefix: str) -> dict[str, bytes]:
    """Return the production assets under one archive path prefix.

    Parameters
    ----------
    prefix : str
        Archive path prefix for each asset.

    Returns
    -------
    dict[str, bytes]
        Each asset's full member name and bytes.
    """
    return {f"{prefix}{name}": content for name, content in web().items()}


def wheel_members(version: str = VERSION) -> dict[str, bytes]:
    """Return one complete, valid wheel member set.

    Parameters
    ----------
    version : str, optional
        Version used in the metadata directory.

    Returns
    -------
    dict[str, bytes]
        Every member a conforming wheel must carry.
    """
    metadata = f"ishiban-{version}.dist-info/"
    return {
        **dict.fromkeys(sorted(PACKAGE_SOURCE_FILES), b""),
        **web_entries("ishiban/web/"),
        "ishiban/migrations/env.py": b"",
        "ishiban/migrations/script.py.mako": b"",
        "ishiban/migrations/versions/0001_initial_journal.py": b"",
        "ishiban/migrations/versions/0002_repository_default_branches.py": b"",
        f"{metadata}METADATA": b"",
        f"{metadata}WHEEL": b"",
        f"{metadata}entry_points.txt": b"",
    }


def sdist_members(version: str = VERSION) -> dict[str, bytes]:
    """Return one complete, valid sdist member set.

    Parameters
    ----------
    version : str, optional
        Version used in the archive root.

    Returns
    -------
    dict[str, bytes]
        Every member a conforming sdist must carry.
    """
    root = f"ishiban-{version}/"
    return {
        f"{root}pyproject.toml": b"",
        f"{root}README.md": b"",
        f"{root}LICENSE": b"",
        f"{root}.gitignore": b"",
        f"{root}PKG-INFO": b"",
        **{f"{root}{name}": b"" for name in sorted(PACKAGE_SOURCE_FILES)},
        **web_entries(f"{root}ishiban/web/"),
        **{f"{root}{name}": b"" for name in MIGRATION_FILES},
    }


def write_wheel(
    directory: pathlib.Path,
    members: cabc.Mapping[str, bytes],
    name: str = WHEEL_NAME,
) -> pathlib.Path:
    """Write one wheel archive and return its path.

    Parameters
    ----------
    directory : pathlib.Path
        Directory that receives the archive.
    members : collections.abc.Mapping[str, bytes]
        Member names and their bytes.
    name : str, optional
        Archive filename.

    Returns
    -------
    pathlib.Path
        The written wheel.
    """
    path = directory / name
    with zipfile.ZipFile(path, "w") as archive:
        for member, content in members.items():
            archive.writestr(member, content)
    return path


def write_sdist(
    directory: pathlib.Path,
    members: cabc.Mapping[str, bytes],
    name: str = SDIST_NAME,
    *,
    symlinks: tuple[str, ...] = (),
) -> pathlib.Path:
    """Write one gzipped tar sdist and return its path.

    Parameters
    ----------
    directory : pathlib.Path
        Directory that receives the archive.
    members : collections.abc.Mapping[str, bytes]
        Member names and their bytes.
    name : str, optional
        Archive filename.
    symlinks : tuple[str, ...], optional
        Member names written as symlinks.

    Returns
    -------
    pathlib.Path
        The written sdist.
    """
    path = directory / name
    with tarfile.open(path, "w:gz") as archive:
        for member, content in members.items():
            info = tarfile.TarInfo(member)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        for member in symlinks:
            info = tarfile.TarInfo(member)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            archive.addfile(info)
    return path


def write_pair(
    directory: pathlib.Path,
    *,
    wheel: cabc.Mapping[str, bytes] | None = None,
    sdist: cabc.Mapping[str, bytes] | None = None,
) -> None:
    """Write a wheel and sdist, replacing either complete member set.

    Parameters
    ----------
    directory : pathlib.Path
        Directory that receives both archives.
    wheel : collections.abc.Mapping[str, bytes] | None, optional
        Complete wheel member set; the default set is used when omitted.
    sdist : collections.abc.Mapping[str, bytes] | None, optional
        Complete sdist member set; the default set is used when omitted.
    """
    write_wheel(directory, wheel_members() if wheel is None else wheel)
    write_sdist(directory, sdist_members() if sdist is None else sdist)


def accept_pair(directory: pathlib.Path) -> None:
    """Write a complete wheel and sdist and require acceptance.

    Parameters
    ----------
    directory : pathlib.Path
        Directory that receives both archives.
    """
    write_pair(directory)
    inspector.inspect(directory)


def write_web_pair(directory: pathlib.Path, files: cabc.Mapping[str, bytes]) -> None:
    """Write a valid pair, replacing only the named wheel assets.

    The sdist keeps its default member set.

    Parameters
    ----------
    directory : pathlib.Path
        Directory that receives both archives.
    files : collections.abc.Mapping[str, bytes]
        Replacement web asset bytes keyed by asset name.
    """
    wheel = wheel_members()
    wheel.update({f"ishiban/web/{name}": content for name, content in files.items()})
    write_pair(directory, wheel=wheel)


def accept_web(directory: pathlib.Path, files: cabc.Mapping[str, bytes]) -> None:
    """Write a pair with the named assets and require acceptance.

    Parameters
    ----------
    directory : pathlib.Path
        Directory that receives both archives.
    files : collections.abc.Mapping[str, bytes]
        Replacement web asset bytes keyed by asset name.
    """
    write_web_pair(directory, files)
    inspector.inspect(directory)


def reject_web(
    directory: pathlib.Path, files: cabc.Mapping[str, bytes], fragment: str
) -> None:
    """Write a pair with the named assets and require rejection.

    Parameters
    ----------
    directory : pathlib.Path
        Directory that receives both archives.
    files : collections.abc.Mapping[str, bytes]
        Replacement web asset bytes keyed by asset name.
    fragment : str
        Text the rejection must name.
    """
    write_web_pair(directory, files)
    reject(directory, fragment)


def without(members: dict[str, bytes], name: str) -> dict[str, bytes]:
    """Return ``members`` with ``name`` removed.

    Parameters
    ----------
    members : dict[str, bytes]
        Member names and their bytes.
    name : str
        Member to remove.

    Returns
    -------
    dict[str, bytes]
        A copy without the selected member.
    """
    return {member: content for member, content in members.items() if member != name}


def reject(directory: pathlib.Path, fragment: str) -> None:
    """Require inspection to fail with a message naming ``fragment``.

    Parameters
    ----------
    directory : pathlib.Path
        Directory holding the archives.
    fragment : str
        Text the rejection must name.

    Raises
    ------
    AssertionError
        When inspection accepts the archive or names another fragment.
    """
    with pytest.raises(inspector.DistributionError) as error:
        inspector.inspect(directory)
    if fragment not in str(error.value):
        message = f"The failure must name {fragment}."
        raise AssertionError(message)
