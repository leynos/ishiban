"""Reject release distributions that violate the packaging contract."""

import typing as typ
import zlib

import pytest

from scripts import release_dist_inspect as inspector
from scripts.release_package_files import PACKAGE_SOURCE_FILES
from tests import release_dist_support as support
from tests.release_workflow_support import ROOT

if typ.TYPE_CHECKING:
    import pathlib


def _reject_wheel_member(
    directory: pathlib.Path, member: str, fragment: str, content: bytes = b"private"
) -> None:
    """Write a wheel carrying ``member`` and require rejection."""
    support.write_pair(directory, wheel={**support.wheel_members(), member: content})
    support.reject(directory, fragment)


def test_a_complete_pair_satisfies_the_contract(tmp_path: pathlib.Path) -> None:
    """The reviewed wheel and sdist member sets must be accepted."""
    support.accept_pair(tmp_path)


def test_the_package_manifest_matches_the_source_tree() -> None:
    """Every package module is reviewed before it may travel in a release."""
    sources = {
        path.relative_to(ROOT).as_posix() for path in (ROOT / "ishiban").rglob("*.py")
    }
    assert sources == PACKAGE_SOURCE_FILES, (
        "the release manifest must name every package module"
    )


def test_an_html_reference_without_its_asset_is_rejected(
    tmp_path: pathlib.Path,
) -> None:
    """Every root-relative document reference must resolve inside the archive."""
    sdist = support.sdist_members()
    sdist[f"{support.ROOT}ishiban/web/index.html"] = (
        b'<link href="/styles.css"><script src="/missing.js"></script>'
    )
    support.write_pair(tmp_path, sdist=sdist)
    support.reject(tmp_path, "missing.js")


@pytest.mark.parametrize(
    ("files", "fragment"),
    [
        (
            {"styles.css": b"@font-face { src: url(fonts/board.woff2); }"},
            "board.woff2",
        ),
        ({"index.html": b'<script src="missing.js"></script>'}, "missing.js"),
        ({"styles.css": b'@import "fonts.css";'}, "fonts.css"),
        ({"styles.css": b'body { background: URL("missing.js"); }'}, "missing.js"),
        (
            {
                "styles.css": (
                    b"/* url(commented.svg) */ body { background: url(missing.png); }"
                )
            },
            "missing.png",
        ),
    ],
    ids=["css-font", "html-script", "css-import", "uppercase-url", "after-comment"],
)
def test_a_local_reference_must_be_packaged(
    tmp_path: pathlib.Path, files: dict[str, bytes], fragment: str
) -> None:
    """Local CSS urls and relative HTML references must resolve in the bundle."""
    support.reject_web(tmp_path, files, fragment)


def test_root_relative_css_urls_resolve_without_a_double_slash(
    tmp_path: pathlib.Path,
) -> None:
    """A CSS ``url("/app.js")`` names the packaged asset, not ``web//app.js``."""
    support.write_web_pair(
        tmp_path, {"styles.css": b'body { background: url("/app.js"); }'}
    )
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
        {"index.html": b'<script src="/./app.js"></script>'},
        {"styles.css": b"body { background: url(HTTPS://example.test/a.woff2); }"},
        {
            "styles.css": (
                b"/* url(commented.svg) */ .badge::after "
                b'{ content: "url(displayed.svg)"; }'
            )
        },
    ],
    ids=[
        "relative-and-query",
        "nested-data-uri",
        "dot-segment",
        "uppercase-remote",
        "comment-and-content",
    ],
)
def test_a_valid_web_reference_set_is_accepted(
    tmp_path: pathlib.Path, files: dict[str, bytes]
) -> None:
    """Relative, query-bearing and nested data-URI references are all valid."""
    support.accept_web(tmp_path, files)


@pytest.mark.parametrize(
    ("member", "fragment"),
    [
        ("ishiban/cli.py", "missing ishiban/cli.py"),
        ("ishiban/migrations/env.py", "missing ishiban/migrations/env.py"),
        ("ishiban/web/app.js", "missing ishiban/web/app.js"),
    ],
    ids=["cli", "migration", "frontend"],
)
def test_a_required_member_is_required(
    tmp_path: pathlib.Path, member: str, fragment: str
) -> None:
    """Migrations and the browser bundle must both travel in the wheel."""
    support.write_pair(tmp_path, wheel=support.without(support.wheel_members(), member))
    support.reject(tmp_path, fragment)


def test_both_archives_report_their_problems_in_one_run(
    tmp_path: pathlib.Path,
) -> None:
    """A fault in each distribution must surface together, not one at a time."""
    wheel = support.without(support.wheel_members(), "ishiban/web/styles.css")
    sdist = support.without(support.sdist_members(), f"{support.ROOT}README.md")

    support.write_pair(tmp_path, wheel=wheel, sdist=sdist)
    with pytest.raises(inspector.DistributionError) as error:
        inspector.inspect(tmp_path)

    message = str(error.value)
    assert "styles.css" in message, "the wheel's fault must be reported"
    assert "README.md" in message, "the sdist's fault must also be reported"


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
    support.write_pair(tmp_path, sdist={**support.sdist_members(), member: b"private"})
    support.reject(tmp_path, "unexpected member")


def test_the_wheel_rejects_a_development_member(tmp_path: pathlib.Path) -> None:
    """The wheel ships the package and its metadata only."""
    _reject_wheel_member(tmp_path, "tests/test_api.py", "tests/test_api.py")


@pytest.mark.parametrize(
    "member",
    [
        "ishiban/.env.production",
        "ishiban/web/extra.js",
        "ishiban/debug/credentials.py",
        "ishiban/credentials.py",
        "ishiban/storage/credentials.py",
        "migrations/extra.py",
    ],
    ids=[
        "hidden-file",
        "extra-asset",
        "nested-unreviewed-module",
        "root-credentials",
        "storage-credentials",
        "extra-migration",
    ],
)
def test_the_sdist_rejects_unreviewed_source_members(
    tmp_path: pathlib.Path, member: str
) -> None:
    """A directory root is not permission to ship anything beneath it."""
    support.write_pair(
        tmp_path,
        sdist={**support.sdist_members(), f"{support.ROOT}{member}": b"private"},
    )
    support.reject(tmp_path, "unexpected member")


@pytest.mark.parametrize(
    "member", [".gitignore", "PKG-INFO"], ids=["gitignore", "pkg-info"]
)
def test_the_sdist_requires_generated_metadata(
    tmp_path: pathlib.Path, member: str
) -> None:
    """Hatch's generated top-level members are mandatory, not merely allowed."""
    support.write_pair(
        tmp_path,
        sdist=support.without(support.sdist_members(), f"{support.ROOT}{member}"),
    )
    support.reject(tmp_path, f"missing {member}")


@pytest.mark.parametrize(
    "member",
    [
        "ishiban/.env.production",
        "ishiban/web/extra.js",
        "ishiban/migrations/extra.py",
        "ishiban/debug/credentials.py",
        "ishiban/credentials.py",
        "ishiban/storage/credentials.py",
        "ishiban-0.1.0.dist-info/private.txt",
    ],
    ids=[
        "hidden-file",
        "extra-asset",
        "extra-migration",
        "nested-unreviewed-module",
        "root-credentials",
        "storage-credentials",
        "extra-metadata",
    ],
)
def test_the_wheel_rejects_unreviewed_package_members(
    tmp_path: pathlib.Path, member: str
) -> None:
    """Every wheel member needs an explicit place on the reviewed allowlist."""
    _reject_wheel_member(tmp_path, member, "unexpected member")


@pytest.mark.parametrize("member", ["../escape.txt", "/absolute.txt", "..\\x"])
def test_unsafe_member_paths_are_rejected(tmp_path: pathlib.Path, member: str) -> None:
    """Archive members must be relative and free of traversal."""
    _reject_wheel_member(tmp_path, member, "unsafe member", content=b"escape")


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
        support.write_wheel(
            tmp_path,
            support.wheel_members(),
            name=f"ishiban-0.1.{index}-py3-none-any.whl",
        )
    for index in range(sdists):
        support.write_sdist(
            tmp_path,
            support.sdist_members(),
            name=f"ishiban-0.1.{index}.tar.gz",
        )
    support.reject(tmp_path, "expected exactly one")


@pytest.mark.parametrize(
    ("corrupt_wheel", "wheel_fault"),
    [(True, "cannot be read"), (False, "expected exactly one *.whl")],
    ids=["unreadable-wheel", "missing-wheel"],
)
def test_a_wheel_fault_does_not_hide_sdist_problems(
    tmp_path: pathlib.Path, *, corrupt_wheel: bool, wheel_fault: str
) -> None:
    """A wheel fault is one problem, not a reason to skip the sdist."""
    if corrupt_wheel:
        (tmp_path / support.WHEEL_NAME).write_bytes(b"not a zip archive")
    support.write_sdist(
        tmp_path,
        support.without(support.sdist_members(), f"{support.ROOT}README.md"),
    )

    with pytest.raises(inspector.DistributionError) as error:
        inspector.inspect(tmp_path)

    message = str(error.value)
    assert wheel_fault in message, "the wheel fault is reported"
    assert "missing README.md" in message, "the sdist fault is also reported"


@pytest.mark.parametrize(
    "failure",
    [EOFError("truncated archive"), zlib.error("corrupt stream")],
    ids=["truncated", "corrupt-stream"],
)
def test_archive_read_failures_are_reported_as_annotations(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
) -> None:
    """A truncated or corrupt archive must not escape as a traceback."""

    def broken(_directory: pathlib.Path) -> None:
        """Raise the selected archive-read failure."""
        raise failure

    monkeypatch.setattr(inspector, "inspect", broken)
    assert inspector.main([str(tmp_path)]) == 1, "an unreadable archive must fail"
    captured = capsys.readouterr()
    assert "::error title=release-dist-inspect::cannot read distributions" in (
        captured.err
    ), "the failure must be a workflow annotation"


def test_a_version_disagreement_is_rejected(tmp_path: pathlib.Path) -> None:
    """The wheel and sdist must describe the same release."""
    support.write_wheel(tmp_path, support.wheel_members())
    support.write_sdist(
        tmp_path,
        support.sdist_members("0.1.1"),
        name="ishiban-0.1.1.tar.gz",
    )
    support.reject(tmp_path, "differs from sdist")


def test_archive_content_cannot_forge_workflow_commands(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A member name must not start a second workflow command."""
    member = "ishiban/x\n::add-mask::value"
    support.write_pair(
        tmp_path,
        wheel={**support.wheel_members(), member: b"private"},
    )

    assert inspector.main([str(tmp_path)]) == 1, "the member must be rejected"
    error = capsys.readouterr().err
    assert "%0A::add-mask::value" in error, "the newline must be encoded"
    assert "\n::add-mask::value" not in error, "the member must stay on one line"


def test_an_unreadable_archive_reports_an_annotation(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A corrupt build must fail as an annotation, never as a traceback."""
    (tmp_path / support.WHEEL_NAME).write_bytes(b"not a zip archive")
    support.write_sdist(tmp_path, support.sdist_members())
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
    support.write_pair(tmp_path)
    assert inspector.main([str(tmp_path)]) == 0, "A valid pair must pass."
    captured = capsys.readouterr()
    assert "Distribution contract satisfied" in captured.out, (
        "Success must be reported."
    )
    assert not captured.err, "Success must not emit errors."
