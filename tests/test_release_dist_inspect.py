"""Reject release distributions that violate the packaging contract."""

import io
import tarfile
import typing as typ
import zipfile

import pytest

from scripts import release_dist_inspect as inspector
from scripts.release_dist_archive import MIGRATION_FILES

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

_VERSION = "0.1.0"
_WHEEL_NAME = f"ishiban-{_VERSION}-py3-none-any.whl"
_SDIST_NAME = f"ishiban-{_VERSION}.tar.gz"
_ROOT = f"ishiban-{_VERSION}/"
_HTML = b'<link href="/styles.css"><script src="/app.js"></script>'
_CSS = b"body { color: red; }"


def _web(files: cabc.Mapping[str, bytes] | None = None) -> dict[str, bytes]:
    """Return the three production assets, optionally replacing their bytes.

    Returns
    -------
    dict[str, bytes]
        The three asset names and their bytes.
    """
    return {
        "index.html": _HTML,
        "app.js": b"export {};",
        "styles.css": _CSS,
        **(files or {}),
    }


def _web_entries(prefix: str) -> dict[str, bytes]:
    """Return the production assets under one archive path prefix.

    Returns
    -------
    dict[str, bytes]
        Each asset's full member name and bytes.
    """
    return {f"{prefix}{name}": content for name, content in _web().items()}


def _wheel_members(version: str = _VERSION) -> dict[str, bytes]:
    """Return one complete, valid wheel member set.

    Returns
    -------
    dict[str, bytes]
        Every member a conforming wheel must carry.
    """
    metadata = f"ishiban-{version}.dist-info/"
    return {
        "ishiban/__init__.py": b"",
        **_web_entries("ishiban/web/"),
        "ishiban/migrations/env.py": b"",
        "ishiban/migrations/script.py.mako": b"",
        "ishiban/migrations/versions/0001_initial_journal.py": b"",
        f"{metadata}METADATA": b"",
        f"{metadata}WHEEL": b"",
        f"{metadata}entry_points.txt": b"",
    }


def _sdist_members(version: str = _VERSION) -> dict[str, bytes]:
    """Return one complete, valid sdist member set.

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
        f"{root}ishiban/__init__.py": b"",
        **_web_entries(f"{root}ishiban/web/"),
        **{f"{root}{name}": b"" for name in MIGRATION_FILES},
    }


def _write_wheel(
    directory: pathlib.Path,
    members: cabc.Mapping[str, bytes],
    name: str = _WHEEL_NAME,
) -> pathlib.Path:
    """Write one wheel archive and return its path.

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


def _write_sdist(
    directory: pathlib.Path,
    members: cabc.Mapping[str, bytes],
    name: str = _SDIST_NAME,
    *,
    symlinks: tuple[str, ...] = (),
) -> pathlib.Path:
    """Write one gzipped tar sdist and return its path.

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


def _write_pair(
    directory: pathlib.Path,
    *,
    wheel: cabc.Mapping[str, bytes] | None = None,
    sdist: cabc.Mapping[str, bytes] | None = None,
) -> None:
    """Write a wheel and sdist, replacing either member set when supplied."""
    _write_wheel(directory, wheel or _wheel_members())
    _write_sdist(directory, sdist or _sdist_members())


def _write_web_pair(directory: pathlib.Path, files: cabc.Mapping[str, bytes]) -> None:
    """Write a valid pair, replacing the named production assets."""
    wheel = _wheel_members()
    wheel.update({f"ishiban/web/{name}": content for name, content in files.items()})
    _write_pair(directory, wheel=wheel)


def _accept_web(directory: pathlib.Path, files: cabc.Mapping[str, bytes]) -> None:
    """Write a pair with the named assets and require acceptance."""
    _write_web_pair(directory, files)
    inspector.inspect(directory)


def _reject_web(
    directory: pathlib.Path, files: cabc.Mapping[str, bytes], fragment: str
) -> None:
    """Write a pair with the named assets and require rejection."""
    _write_web_pair(directory, files)
    _reject(directory, fragment)


def _without(members: dict[str, bytes], name: str) -> dict[str, bytes]:
    """Return ``members`` with ``name`` removed.

    Returns
    -------
    dict[str, bytes]
        A copy without the selected member.
    """
    return {member: content for member, content in members.items() if member != name}


def _reject(directory: pathlib.Path, fragment: str) -> None:
    """Require inspection to fail with a message naming ``fragment``."""
    with pytest.raises(inspector.DistributionError) as error:
        inspector.inspect(directory)
    assert fragment in str(error.value), f"The failure must name {fragment}."


def test_a_complete_pair_satisfies_the_contract(tmp_path: pathlib.Path) -> None:
    """The reviewed wheel and sdist member sets must be accepted."""
    _write_pair(tmp_path)
    inspector.inspect(tmp_path)


def test_an_html_reference_without_its_asset_is_rejected(
    tmp_path: pathlib.Path,
) -> None:
    """Every root-relative document reference must resolve inside the archive."""
    sdist = _sdist_members()
    sdist[f"{_ROOT}ishiban/web/index.html"] = (
        b'<link href="/styles.css"><script src="/missing.js"></script>'
    )
    _write_pair(tmp_path, sdist=sdist)
    _reject(tmp_path, "missing.js")


@pytest.mark.parametrize(
    ("files", "fragment"),
    [
        (
            {"styles.css": b"@font-face { src: url(fonts/board.woff2); }"},
            "board.woff2",
        ),
        ({"index.html": b'<script src="missing.js"></script>'}, "missing.js"),
    ],
    ids=["css-font", "html-script"],
)
def test_a_local_reference_must_be_packaged(
    tmp_path: pathlib.Path, files: dict[str, bytes], fragment: str
) -> None:
    """Local CSS urls and relative HTML references must resolve in the bundle."""
    _reject_web(tmp_path, files, fragment)


def test_root_relative_css_urls_resolve_without_a_double_slash(
    tmp_path: pathlib.Path,
) -> None:
    """A CSS ``url("/app.js")`` names the packaged asset, not ``web//app.js``."""
    _write_web_pair(tmp_path, {"styles.css": b'body { background: url("/app.js"); }'})
    inspector.inspect(tmp_path)


@pytest.mark.parametrize(
    "files",
    [
        {
            "index.html": (
                b'<link href="styles.css"><script src="app.js?v=1#entry"></script>'
            )
        },
        {
            "styles.css": (
                b"""body { background: url("data:image/svg+xml,%3Cfilter id='a'%3E"""
                b"""url(%23a)%3C/filter%3E"); }"""
            )
        },
    ],
    ids=["relative-and-query", "nested-data-uri"],
)
def test_a_valid_web_reference_set_is_accepted(
    tmp_path: pathlib.Path, files: dict[str, bytes]
) -> None:
    """Relative, query-bearing and nested data-URI references are all valid."""
    _accept_web(tmp_path, files)


@pytest.mark.parametrize(
    ("member", "fragment"),
    [
        ("ishiban/migrations/env.py", "missing ishiban/migrations/env.py"),
        ("ishiban/web/app.js", "missing ishiban/web/app.js"),
    ],
    ids=["migration", "frontend"],
)
def test_a_required_member_is_required(
    tmp_path: pathlib.Path, member: str, fragment: str
) -> None:
    """Migrations and the browser bundle must both travel in the wheel."""
    _write_pair(tmp_path, wheel=_without(_wheel_members(), member))
    _reject(tmp_path, fragment)


@pytest.mark.parametrize(
    "member",
    [
        "ishiban-0.1.0/tests/test_api.py",
        "ishiban-0.1.0/.ishiban/observatory.sqlite3",
        "ishiban-0.1.0/.env",
        "ishiban-0.1.0/docs/users-guide.md",
        "ishiban-0.1.0/node_modules/effect/index.js",
    ],
    ids=["tests", "private-state", "credentials", "docs", "dependencies"],
)
def test_the_sdist_rejects_development_members(
    tmp_path: pathlib.Path, member: str
) -> None:
    """Only the reviewed source allowlist may travel in the sdist."""
    _write_pair(tmp_path, sdist={**_sdist_members(), member: b"private"})
    _reject(tmp_path, "unexpected member")


def test_the_wheel_rejects_a_development_member(tmp_path: pathlib.Path) -> None:
    """The wheel ships the package and its metadata only."""
    _write_pair(tmp_path, wheel={**_wheel_members(), "tests/test_api.py": b"private"})
    _reject(tmp_path, "tests/test_api.py")


@pytest.mark.parametrize("member", ["../escape.txt", "/absolute.txt", "..\\x"])
def test_unsafe_member_paths_are_rejected(tmp_path: pathlib.Path, member: str) -> None:
    """Archive members must be relative and free of traversal."""
    _write_pair(tmp_path, wheel={**_wheel_members(), member: b"escape"})
    _reject(tmp_path, "unsafe member")


@pytest.mark.parametrize(
    "counts",
    [(0, 1), (2, 1), (1, 0), (1, 2)],
    ids=["no-wheel", "two-wheels", "no-sdist", "two-sdists"],
)
def test_the_archive_cardinality_is_exact(
    tmp_path: pathlib.Path, counts: tuple[int, int]
) -> None:
    """Exactly one wheel and one sdist must be present."""
    wheels, sdists = counts
    for index in range(wheels):
        _write_wheel(
            tmp_path,
            _wheel_members(),
            name=f"ishiban-0.1.{index}-py3-none-any.whl",
        )
    for index in range(sdists):
        _write_sdist(
            tmp_path,
            _sdist_members(),
            name=f"ishiban-0.1.{index}.tar.gz",
        )
    _reject(tmp_path, "expected exactly one")


def test_a_version_disagreement_is_rejected(tmp_path: pathlib.Path) -> None:
    """The wheel and sdist must describe the same release."""
    _write_wheel(tmp_path, _wheel_members())
    _write_sdist(
        tmp_path,
        _sdist_members("0.1.1"),
        name="ishiban-0.1.1.tar.gz",
    )
    _reject(tmp_path, "differs from sdist")


def test_an_unreadable_archive_reports_an_annotation(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A corrupt build must fail as an annotation, never as a traceback."""
    (tmp_path / _WHEEL_NAME).write_bytes(b"not a zip archive")
    _write_sdist(tmp_path, _sdist_members())
    assert inspector.main([str(tmp_path)]) == 1, "A corrupt archive must fail."
    captured = capsys.readouterr()
    assert "::error title=release-dist-inspect::" in captured.err, (
        "The failure must be reported as a workflow annotation."
    )
    assert "Traceback" not in captured.err, (
        "A corrupt archive must not escape as a traceback."
    )


def test_a_valid_pair_passes_the_command_line(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command line reports success only after every rule passes."""
    _write_pair(tmp_path)
    assert inspector.main([str(tmp_path)]) == 0, "A valid pair must pass."
    captured = capsys.readouterr()
    assert "Distribution contract satisfied" in captured.out, (
        "Success must be reported."
    )
    assert not captured.err, "Success must not emit errors."
