"""In-process contracts for the standard-library release scripts.

The workflow runs these modules as children, which the coverage lane does not
instrument. These direct calls keep their bounded CLI wiring visible without
duplicating the executed-step scenarios.
"""

import json
import typing as typ

import pytest

from scripts import release_assets_cli, release_version
from scripts.release_assets import PypiFile, ReleaseAssetError
from scripts.release_staging import (
    State,
    apply_pypi_actions,
    carryover,
    plan_pypi,
    verify,
)
from tests.release_asset_provenance import (
    provenance_record,
    sha256_hex,
)
from tests.release_reconciliation_support import holdings

if typ.TYPE_CHECKING:
    import pathlib

_ASSET = "ishiban-1.2.3-py3-none-any.whl"
_SDIST = "ishiban-1.2.3.tar.gz"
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


def test_stage_pypi_requires_the_index(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Staging without the index would treat PyPI as empty."""
    publish = tmp_path / "publish"
    publish.mkdir()
    (publish / _ASSET).write_bytes(b"local")
    assets = _write_json(tmp_path / "assets.json", {"assets": []})
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github-output"))

    assert (
        release_assets_cli.main([
            "stage-pypi",
            "--publish",
            str(publish),
            "--assets",
            str(assets),
            "--github-files",
            str(tmp_path / "carried"),
            "--provenance",
            str(tmp_path / "provenance"),
        ])
        == 1
    ), "stage-pypi must require the index"
    assert "--index is required for stage-pypi" in capsys.readouterr().err, (
        "the failure must name the missing index"
    )


def test_plan_pypi_does_not_mutate_the_publish_directory(
    tmp_path: pathlib.Path,
) -> None:
    """Planning validates carried bytes without removing or copying anything."""
    publish, carried, provenance = (
        tmp_path / "publish",
        tmp_path / "carried",
        tmp_path / "provenance",
    )
    for directory in (publish, carried, provenance):
        directory.mkdir()
    (publish / _ASSET).write_bytes(b"local")
    (carried / _ASSET).write_bytes(b"prior")
    (provenance / f"{_ASSET}.json").write_text(
        json.dumps(provenance_record(_ASSET, sha256_hex(b"prior"))),
        encoding="utf-8",
    )
    state = State(publish, {}, {_ASSET: sha256_hex(b"prior")})
    before = holdings(publish)

    planned = plan_pypi(state, carried, provenance)

    assert holdings(publish) == before, "planning must not change the publish files"
    assert planned.remaining, "the carried bytes must remain to upload"
    assert planned.notices(), "the plan must carry an operator notice"


def test_apply_pypi_removes_and_copies_exactly_the_planned_files(
    tmp_path: pathlib.Path,
) -> None:
    """The applier performs only the explicit remove and copy actions."""
    publish, carried, provenance = (
        tmp_path / "publish",
        tmp_path / "carried",
        tmp_path / "provenance",
    )
    for directory in (publish, carried, provenance):
        directory.mkdir()
    (publish / _ASSET).write_bytes(b"local wheel")
    (publish / _SDIST).write_bytes(b"local sdist")
    (carried / _SDIST).write_bytes(b"prior sdist")
    (provenance / f"{_SDIST}.json").write_text(
        json.dumps(provenance_record(_SDIST, sha256_hex(b"prior sdist"))),
        encoding="utf-8",
    )
    state = State(
        publish,
        {_ASSET: PypiFile(sha256_hex(b"local wheel"), "https://pypi.test/wheel")},
        {_SDIST: sha256_hex(b"prior sdist")},
    )

    apply_pypi_actions(plan_pypi(state, carried, provenance))

    assert not (publish / _ASSET).exists(), "PyPI-held files must be removed"
    assert (publish / _SDIST).read_bytes() == b"prior sdist", (
        "verified carried bytes must replace the local copy"
    )


def test_carryover_and_verify_do_not_write(tmp_path: pathlib.Path) -> None:
    """Read-only reconciliation never changes the publish or bundle trees."""
    publish, bundles = tmp_path / "publish", tmp_path / "bundles"
    publish.mkdir()
    bundles.mkdir()
    (publish / _ASSET).write_bytes(b"same")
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
        {"assets": [_asset_record(_ASSET, b"same", asset_id=1)]},
    )
    state = State.load(publish, index, assets)
    before = (holdings(publish), holdings(bundles))

    assert carryover(state) == [_ASSET], "the carried name must be reported"
    assert verify(state, bundles), "the unattached bundle must be reported"
    assert (holdings(publish), holdings(bundles)) == before, (
        "neither read-only command may write"
    )


def test_a_digest_less_github_asset_stops_pypi_staging(
    tmp_path: pathlib.Path,
) -> None:
    """A name GitHub holds without a digest fails staging, not later."""
    publish = tmp_path / "publish"
    publish.mkdir()
    (publish / _ASSET).write_bytes(b"rebuilt")
    state = State(
        publish,
        {_ASSET: PypiFile(sha256_hex(b"published"), "https://pypi.test/wheel")},
        {_ASSET: None},
    )

    with pytest.raises(ReleaseAssetError, match="no SHA-256 digest"):
        plan_pypi(state, tmp_path / "carried", tmp_path / "provenance")


def test_carryover_and_verify_reject_unsafe_staged_names(
    tmp_path: pathlib.Path,
) -> None:
    """An unsafe staged name fails both read-only release commands."""
    publish = tmp_path / "publish"
    publish.mkdir()
    (publish / "..hidden").write_bytes(b"unsafe")
    state = State(publish, {}, {})

    for command in (
        lambda: carryover(state),
        lambda: verify(state, tmp_path / "bundles"),
    ):
        with pytest.raises(ReleaseAssetError, match="unsafe artefact names"):
            command()
