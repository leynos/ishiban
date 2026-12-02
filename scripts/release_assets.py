"""Reconcile release artefacts across PyPI and the GitHub Release.

PyPI bytes remain canonical. Carried GitHub bytes require approved provenance,
and so do PyPI bytes uploaded to the GitHub Release. Identical local bytes
remain, unverified differences stop staging, and each destination receives only
missing names.

The CLI imports this module in the PyPI-token job, so it stays
standard-library-only; workflow ``curl``/``gh`` steps own network access.
``scripts/release_github_upload.py`` assembles and checks the upload set the
GitHub Release receives.
"""

import dataclasses as dc
import enum
import hashlib
import json
import re
import typing as typ
import urllib.parse

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

#: The PEP 691 JSON simple index; relative file URLs resolve against it.
INDEX_URL = "https://pypi.org/simple/ishiban/"

#: Artefact names this module will stage. Wheel and sdist names never need
#: more, and the bound keeps a name safe as a path and as a TSV field.
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
_DIGEST_PREFIX = "sha256:"


class ReleaseAssetError(Exception):
    """A release asset is missing, unsafe, untrusted, or holds unexpected bytes."""


class Source(enum.StrEnum):
    """Where one artefact name's canonical bytes come from."""

    PYPI = "pypi"
    GITHUB = "github"
    LOCAL = "local"


@dc.dataclass(frozen=True, slots=True)
class Plan:
    """The canonical source of each name and what each destination lacks."""

    canonical: dict[str, Source]
    pypi_uploads: frozenset[str]
    github_uploads: frozenset[str]


def _canonical_source(
    name: str,
    on_pypi: cabc.Collection[str],
    on_github: cabc.Collection[str],
) -> Source:
    """Choose one name's canonical bytes, preserving the precedence rule.

    Returns
    -------
    Source
        PyPI first, then GitHub, then this run's local build.
    """
    if name in on_pypi:
        return Source.PYPI
    if name in on_github:
        return Source.GITHUB
    return Source.LOCAL


def plan(
    local: cabc.Iterable[str],
    on_pypi: cabc.Collection[str],
    on_github: cabc.Collection[str],
) -> Plan:
    """Choose each name's canonical bytes and the uploads each side needs.

    Parameters
    ----------
    local : collections.abc.Iterable[str]
        The artefact names this run built and attested.
    on_pypi : collections.abc.Collection[str]
        Names PyPI already holds.
    on_github : collections.abc.Collection[str]
        Names the tag's GitHub Release already holds, draft or published.

    Returns
    -------
    Plan
        PyPI takes precedence over GitHub, and GitHub over this run's bytes;
        each destination is sent exactly the names it lacks.

    Examples
    --------
    >>> plan(["i.whl"], set(), {"i.whl"}).canonical["i.whl"]
    <Source.GITHUB: 'github'>
    """
    names = frozenset(local)
    canonical = {name: _canonical_source(name, on_pypi, on_github) for name in names}
    return Plan(
        canonical=canonical,
        pypi_uploads=frozenset(name for name in names if name not in on_pypi),
        github_uploads=frozenset(name for name in names if name not in on_github),
    )


def mismatches(
    local: cabc.Iterable[str],
    pypi_digests: cabc.Mapping[str, str],
    github_digests: cabc.Mapping[str, str | None],
) -> list[str]:
    """Describe every name the two destinations do not hold identically.

    Parameters
    ----------
    local : collections.abc.Iterable[str]
        The artefact names the release must carry.
    pypi_digests : collections.abc.Mapping[str, str]
        PyPI's SHA-256 hex digest for each name it holds.
    github_digests : collections.abc.Mapping[str, str | None]
        The GitHub Release's SHA-256 hex digest per asset, ``None`` when
        GitHub reports none.

    Returns
    -------
    list[str]
        One message per missing or differing name; empty when they agree.

    Examples
    --------
    >>> mismatches(["i.whl"], {"i.whl": "ab"}, {"i.whl": "ab"})
    []
    """
    return [
        problem
        for name in sorted(set(local))
        if (problem := _mismatch(name, pypi_digests, github_digests))
    ]


def _mismatch(
    name: str,
    pypi_digests: cabc.Mapping[str, str],
    github_digests: cabc.Mapping[str, str | None],
) -> str | None:
    """Describe how one name differs between the destinations, if it does.

    Returns
    -------
    str | None
        The difference, or ``None`` when the destinations agree.
    """
    pypi, github = pypi_digests.get(name), github_digests.get(name)
    if pypi is None:
        return f"{name} is missing from PyPI"
    if github is None:
        return f"{name} is missing from the GitHub Release or has no digest"
    if pypi != github:
        return f"{name} differs: PyPI sha256 {pypi}, GitHub sha256 {github}"
    return None


@dc.dataclass(frozen=True, slots=True)
class PypiFile:
    """One file the PyPI index lists."""

    sha256: str
    url: str


def read_pypi_index(path: pathlib.Path) -> dict[str, PypiFile]:
    """Map each filename in a PEP 691 JSON index to its digest and URL.

    Returns
    -------
    dict[str, PypiFile]
        The indexed files keyed by filename.

    Notes
    -----
    Propagates ``OSError`` when the index cannot be read, and ``ValueError`` or
    ``KeyError`` when the JSON or a required field is malformed. The CLI
    boundary turns those into a release failure.
    """
    document = json.loads(path.read_text(encoding="utf-8"))
    return {
        entry["filename"]: PypiFile(
            sha256=entry["hashes"]["sha256"].lower(),
            url=urllib.parse.urljoin(INDEX_URL, entry["url"]),
        )
        for entry in document.get("files", [])
    }


def unindexed(publish: pathlib.Path, index: pathlib.Path) -> list[str]:
    """List local artefact names absent from the PyPI index.

    Returns
    -------
    list[str]
        Sorted local names the index does not list.
    """
    listed = set(read_pypi_index(index))
    return [name for name in local_names(publish) if name not in listed]


def read_github_asset_records(path: pathlib.Path) -> list[dict[str, object]]:
    """Return every asset record from ``gh release view --json assets``.

    ``gh`` reports the GraphQL node ID in ``id``; the numeric REST ID the
    deletion endpoint needs is the final segment of ``apiUrl``.

    Returns
    -------
    list[dict[str, object]]
        The decoded asset records in release order.
    """
    document = json.loads(path.read_text(encoding="utf-8"))
    assets = document.get("assets", [])
    return [asset for asset in assets if isinstance(asset, dict)]


def _rest_asset_id(asset: dict[str, object]) -> int:
    """Return the numeric REST asset ID carried by one asset record.

    Returns
    -------
    int
        The asset ID the REST deletion endpoint accepts.

    Raises
    ------
    ReleaseAssetError
        When the record has no numeric REST API URL.
    """
    api_url = asset.get("apiUrl")
    if isinstance(api_url, str):
        segment = urllib.parse.urlsplit(api_url).path.rstrip("/").rsplit("/", 1)[-1]
        if segment.isdigit():
            return int(segment)
    name = asset.get("name", "<unnamed>")
    msg = f"GitHub asset {name!r} has no REST API URL"
    raise ReleaseAssetError(msg)


def _needs_removal(asset: dict[str, object], bundles: pathlib.Path | None) -> bool:
    """Return whether GitHub's record cannot safely stand for this run.

    An interrupted upload is incomplete, and a completed provenance bundle
    whose bytes differ from the staged one is stale. Completed distributions
    keep their existing carryover checks.

    Returns
    -------
    bool
        Whether the asset must be removed before reconciliation.
    """
    if asset.get("state") != "uploaded" or asset.get("size") == 0:
        return True
    name = asset.get("name")
    if bundles is None or not isinstance(name, str):
        return False
    staged = bundles / name
    if not staged.is_file():
        return False
    return _digest_hex(asset.get("digest")) != sha256_of(staged)


def incomplete_assets(
    publish: pathlib.Path,
    assets: pathlib.Path,
    bundles: pathlib.Path | None = None,
) -> list[tuple[int, str]]:
    """List expected release assets that cannot stand for this run.

    An interrupted upload can leave a zero-byte or non-``uploaded`` asset that
    occupies the expected filename and blocks a later upload. A completed
    bundle whose digest differs from the staged bundle is stale for the same
    purpose. Only names this run is about to publish are reported, so
    completed or unrelated assets are never touched.

    Returns
    -------
    list[tuple[int, str]]
        The numeric REST asset ID and name of each removable expected asset.

    Notes
    -----
    Propagates ``ReleaseAssetError`` for an unsafe local name or asset record,
    ``OSError`` for unreadable files, and ``ValueError`` or ``KeyError`` for a
    malformed asset listing.
    """
    expected = set(local_names(publish))
    if bundles is not None and bundles.is_dir():
        expected |= {path.name for path in bundles.iterdir() if path.is_file()}
    return [
        (_rest_asset_id(asset), typ.cast("str", asset["name"]))
        for asset in read_github_asset_records(assets)
        if asset.get("name") in expected and _needs_removal(asset, bundles)
    ]


def read_github_assets(path: pathlib.Path) -> dict[str, str | None]:
    """Map each asset in ``gh release view --json assets`` to its digest.

    Returns
    -------
    dict[str, str | None]
        The reported SHA-256 digest per asset name, or ``None``.

    Notes
    -----
    Propagates ``OSError`` when the listing cannot be read, and ``ValueError``
    or ``KeyError`` when the JSON or a required field is malformed.
    """
    document = json.loads(path.read_text(encoding="utf-8"))
    return {
        asset["name"]: _digest_hex(asset.get("digest"))
        for asset in document.get("assets", [])
    }


def _digest_hex(digest: object) -> str | None:
    """Return the hex of a ``sha256:`` digest; ``None`` for any other form.

    Returns
    -------
    str | None
        The lower-case hex digest, or ``None`` when GitHub reported none.
    """
    if isinstance(digest, str) and digest.startswith(_DIGEST_PREFIX):
        return digest.removeprefix(_DIGEST_PREFIX).lower()
    return None


def sha256_of(path: pathlib.Path) -> str:
    """Return the SHA-256 hex digest of one file's bytes.

    Returns
    -------
    str
        The lower-case hexadecimal digest.
    """
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def local_names(directory: pathlib.Path) -> list[str]:
    """List the artefact names in ``directory``, refusing any unsafe name.

    Returns
    -------
    list[str]
        The sorted artefact names.

    Raises
    ------
    ReleaseAssetError
        When any member name is unsafe as a path or TSV field.
    """
    names = sorted(path.name for path in directory.iterdir())
    unsafe = [name for name in names if not SAFE_NAME.fullmatch(name)]
    if unsafe:
        msg = f"refusing unsafe artefact names: {unsafe}"
        raise ReleaseAssetError(msg)
    return names


def require_digest(path: pathlib.Path, expected: str | None) -> None:
    """Raise unless ``path`` holds bytes with the ``expected`` digest.

    Parameters
    ----------
    path : pathlib.Path
        File whose bytes are hashed.
    expected : str | None
        Expected SHA-256 hex digest; ``None`` never matches, because a
        destination that reports no digest establishes nothing.

    Raises
    ------
    ReleaseAssetError
        When the file's digest differs from ``expected``.
    """
    actual = sha256_of(path)
    if expected is None or actual != expected:
        msg = f"{path.name} has sha256 {actual}, expected {expected}"
        raise ReleaseAssetError(msg)
