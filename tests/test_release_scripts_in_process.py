"""In-process contracts for the standard-library release scripts.

The workflow runs these modules as children, which the coverage lane does not
instrument. These direct calls keep their bounded CLI wiring visible without
duplicating the executed-step scenarios.
"""

import json
import typing as typ

import pytest

from scripts import release_assets_cli, release_version
from tests.release_asset_provenance import sha256_hex

if typ.TYPE_CHECKING:
    import pathlib

_ASSET = "ishiban-1.2.3-py3-none-any.whl"
_BUNDLE = "ishiban-v1.2.3-run7-1.sigstore.json"


def _write_json(path: pathlib.Path, document: object) -> pathlib.Path:
    """Write one JSON document and return its path.

    Returns
    -------
    pathlib.Path
        The written document.
    """
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _asset_record(name: str, content: bytes, *, asset_id: int) -> dict[str, object]:
    """Return one gh-shaped completed asset record.

    Returns
    -------
    dict[str, object]
        The asset record.
    """
    return {
        "id": f"RA_fake{asset_id}",
        "apiUrl": (
            f"https://api.github.com/repos/leynos/ishiban/releases/assets/{asset_id}"
        ),
        "name": name,
        "size": len(content),
        "state": "uploaded",
        "digest": f"sha256:{sha256_hex(content)}",
    }


def test_release_version_accepts_a_public_version(
    tmp_path: pathlib.Path,
) -> None:
    """A matching public version writes its prerelease status."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "1.2.3"\n', encoding="utf-8"
    )
    output = tmp_path / "github-output"
    environ = {"TAG_VERSION": "1.2.3", "GITHUB_OUTPUT": str(output)}

    assert release_version.main(environ, tmp_path) == 0, "a matching version must pass"
    assert output.read_text(encoding="utf-8") == "prerelease=false\n", (
        "a matching version must report its prerelease status"
    )


@pytest.mark.parametrize(
    "case",
    [
        ("1.2.2", "1.2.3", "Tag/pyproject.toml mismatch"),
        ("1.2.3+local", "1.2.3+local", "Local version"),
    ],
    ids=["mismatch", "local-label"],
)
def test_release_version_rejects_an_unpublishable_version(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, str, str],
) -> None:
    """A mismatch or local label fails before any output is written."""
    declared, tag_version, expected_title = case
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nversion = "{declared}"\n', encoding="utf-8"
    )
    output = tmp_path / "github-output"
    environ = {"TAG_VERSION": tag_version, "GITHUB_OUTPUT": str(output)}

    assert release_version.main(environ, tmp_path) == 1, (
        "an unpublishable version must fail"
    )
    assert f"title={expected_title}::" in capsys.readouterr().out, (
        "the failure must name the contract"
    )
    assert not output.exists(), "a failed version must not write an output"


def test_drop_incomplete_lists_expected_assets(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The cleanup command lists distributions and bundles it must replace."""
    publish = tmp_path / "publish"
    publish.mkdir()
    (publish / _ASSET).write_bytes(b"rebuilt")
    bundles = tmp_path / "bundles"
    bundles.mkdir()
    (bundles / _BUNDLE).write_bytes(b"bundle")
    assets = _write_json(
        tmp_path / "assets.json",
        {
            "assets": [
                {
                    **_asset_record(_ASSET, b"rebuilt", asset_id=1),
                    "size": 0,
                    "state": "open",
                },
                _asset_record(_BUNDLE, b"stale", asset_id=2),
            ]
        },
    )

    assert (
        release_assets_cli.main([
            "drop-incomplete",
            "--publish",
            str(publish),
            "--assets",
            str(assets),
            "--bundles",
            str(bundles),
        ])
        == 0
    ), "the cleanup command must succeed"
    assert capsys.readouterr().out.splitlines() == [f"1\t{_ASSET}", f"2\t{_BUNDLE}"], (
        "the cleanup must list both removable assets"
    )


def test_verify_reports_a_differing_bundle(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A staged bundle that differs from GitHub's copy stops publication."""
    publish = tmp_path / "publish"
    publish.mkdir()
    (publish / _ASSET).write_bytes(b"same")
    bundles = tmp_path / "bundles"
    bundles.mkdir()
    (bundles / _BUNDLE).write_bytes(b"bundle")
    index = _write_json(
        tmp_path / "index.json",
        {
            "files": [
                {
                    "filename": _ASSET,
                    "url": f"/{_ASSET}",
                    "hashes": {"sha256": sha256_hex(b"same")},
                }
            ]
        },
    )
    assets = _write_json(
        tmp_path / "assets.json",
        {"assets": [_asset_record(_BUNDLE, b"stale", asset_id=1)]},
    )

    assert (
        release_assets_cli.main([
            "verify",
            "--publish",
            str(publish),
            "--index",
            str(index),
            "--assets",
            str(assets),
            "--bundles",
            str(bundles),
        ])
        == 1
    ), "a differing bundle must fail verification"
    assert _BUNDLE in capsys.readouterr().err, "the failure must name the bundle"


def test_stage_pypi_writes_the_remaining_flag(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local-only artefact remains staged and reports that PyPI needs it."""
    publish = tmp_path / "publish"
    publish.mkdir()
    (publish / _ASSET).write_bytes(b"local")
    index = _write_json(tmp_path / "index.json", {"files": []})
    assets = _write_json(tmp_path / "assets.json", {"assets": []})
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert (
        release_assets_cli.main([
            "stage-pypi",
            "--publish",
            str(publish),
            "--index",
            str(index),
            "--assets",
            str(assets),
            "--github-files",
            str(tmp_path / "carried"),
            "--provenance",
            str(tmp_path / "provenance"),
        ])
        == 0
    ), "local-only staging must succeed"
    assert output.read_text(encoding="utf-8") == "remaining=true\n", (
        "the staging flag must remain true"
    )


def test_stage_pypi_requires_the_index(tmp_path: pathlib.Path) -> None:
    """Staging without the index would treat PyPI as empty."""
    publish = tmp_path / "publish"
    publish.mkdir()
    (publish / _ASSET).write_bytes(b"local")
    assets = _write_json(tmp_path / "assets.json", {"assets": []})

    assert (
        release_assets_cli.main([
            "stage-pypi",
            "--publish",
            str(publish),
            "--assets",
            str(assets),
        ])
        == 1
    ), "stage-pypi must require the index"
