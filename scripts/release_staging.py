"""Stage and verify the release assets PyPI and GitHub exchange.

The canonical-source decisions live in ``scripts/release_assets.py``. This
module applies them: it validates carried GitHub bytes and their provenance,
removes names PyPI already holds, replaces carried bytes only when the record
matches, and checks both destinations agree before the release becomes
visible. The CLI imports it in the job that holds the PyPI credential, so it
stays standard-library-only.
"""

import dataclasses as dc
import pathlib  # ruff: ignore[typing-only-standard-library-import] - dataclass fields evaluate it.
import shutil
import typing as typ

from scripts.release_assets import (
    SAFE_NAME,
    Plan,
    PypiFile,
    ReleaseAssetError,
    Source,
    local_names,
    mismatches,
    plan,
    read_github_assets,
    read_pypi_index,
    require_digest,
    sha256_of,
)
from scripts.release_provenance import ProvenanceRecordError, require_matching_record

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def _carried_asset_message(name: str, reason: str) -> str:
    """Build an actionable message for an untrusted carried asset.

    Returns
    -------
    str
        The message naming the asset and the recovery action.
    """
    return (
        f"cannot safely carry GitHub asset {name} to PyPI: {reason}; "
        "rerun once; if still untrusted, delete the named asset and rerun"
    )


def _require_github_digest(name: str, digest: str | None) -> str:
    """Require the release API to report a SHA-256 digest for ``name``.

    Returns
    -------
    str
        The reported SHA-256 hex digest.

    Raises
    ------
    ReleaseAssetError
        When GitHub reports no digest for the carried asset.
    """
    if digest is None:
        message = _carried_asset_message(name, "GitHub reports no SHA-256 digest")
        raise ReleaseAssetError(message)
    return digest


def _verify_carried_asset(
    asset: pathlib.Path, provenance: pathlib.Path, name: str, expected: str
) -> None:
    """Validate carried bytes and provenance, with an actionable error.

    Raises
    ------
    ReleaseAssetError
        When the bytes or the provenance record cannot be trusted.
    """
    try:
        require_digest(asset, expected)
        require_matching_record(provenance / f"{name}.json", name, expected)
    except OSError as error:
        message = _carried_asset_message(
            name, "cannot read the downloaded GitHub bytes"
        )
        raise ReleaseAssetError(message) from error
    except (ReleaseAssetError, ProvenanceRecordError) as error:
        raise ReleaseAssetError(_carried_asset_message(name, str(error))) from error


@dc.dataclass(frozen=True, slots=True)
class State:
    """The run's artefacts and what each destination already holds."""

    publish: pathlib.Path
    pypi: dict[str, PypiFile]
    github: dict[str, str | None]

    @classmethod
    def load(
        cls, publish: pathlib.Path, index: pathlib.Path | None, assets: pathlib.Path
    ) -> State:
        """Read the staged artefacts, the PyPI index, and the asset listing.

        Returns
        -------
        State
            The loaded release state.
        """
        pypi = read_pypi_index(index) if index is not None else {}
        return cls(publish, pypi, read_github_assets(assets))

    def plan(self) -> Plan:
        """Plan this run's uploads against both destinations.

        Returns
        -------
        Plan
            The canonical sources and the per-destination upload sets.
        """
        return plan(local_names(self.publish), self.pypi, self.github)


def carryover(state: State) -> list[str]:
    """Return the names whose GitHub bytes PyPI may need.

    Returns
    -------
    list[str]
        The sorted names present locally and on the GitHub Release.
    """
    return sorted(set(local_names(state.publish)) & set(state.github))


def _prepare_carried_asset(
    state: State, name: str, github_files: pathlib.Path, provenance: pathlib.Path
) -> pathlib.Path | None:
    """Validate a carried asset, or return ``None`` when local bytes match.

    Returns
    -------
    pathlib.Path | None
        The verified carried file, or ``None`` when local bytes already match.

    Raises
    ------
    ReleaseAssetError
        When the carried bytes or their provenance cannot be trusted.
    """
    if not SAFE_NAME.fullmatch(name):
        msg = f"refusing unsafe GitHub asset name: {name!r}"
        raise ReleaseAssetError(msg)

    artefact = state.publish / name
    expected = _require_github_digest(name, state.github[name])
    if sha256_of(artefact) == expected:
        return None
    asset = github_files / name
    _verify_carried_asset(asset, provenance, name, expected)
    return asset


def _require_trusted_pypi(
    state: State,
    name: str,
    github_files: pathlib.Path,
    provenance: pathlib.Path,
) -> None:
    """Require differing PyPI bytes to carry approved prior-run provenance.

    PyPI's copy is canonical whenever it holds the name. When it also appears
    on the GitHub Release and those bytes differ from this run's attested
    build, the only remaining evidence is the attestation for the identical
    GitHub asset, so that record must verify. A name only PyPI holds was
    written by Trusted Publishing and is not a carried GitHub asset.

    Raises
    ------
    ReleaseAssetError
        When PyPI's bytes differ from this run's build, the GitHub Release
        holds the same name, and its matching asset has no approved
        provenance.
    """
    pypi = state.pypi[name].sha256
    if sha256_of(state.publish / name) == pypi:
        return
    github = state.github.get(name)
    if github is None:
        return
    if github != pypi:
        message = _carried_asset_message(
            name, "PyPI bytes differ from the GitHub asset"
        )
        raise ReleaseAssetError(message)
    _verify_carried_asset(github_files / name, provenance, name, pypi)


def _apply_pypi_choice(
    name: str,
    source: Source,
    artefact: pathlib.Path,
    carried: cabc.Mapping[str, pathlib.Path],
) -> None:
    """Apply one already-validated source choice to the publish directory."""
    if source is Source.PYPI:
        print(f"::notice::Skipping {name}: already on PyPI")
        artefact.unlink()
    elif source is Source.GITHUB:
        asset = carried.get(name)
        if asset is None:
            print(f"::notice::Retaining this run's attested bytes for {name}")
        else:
            print(f"::notice::Uploading verified GitHub Release bytes for {name}")
            shutil.copyfile(asset, artefact)


def stage_pypi(
    state: State, github_files: pathlib.Path, provenance: pathlib.Path
) -> bool:
    """Leave in ``publish`` exactly the canonical bytes PyPI lacks.

    Parameters
    ----------
    state : State
        The staged artefacts and both destinations' holdings.
    github_files : pathlib.Path
        The GitHub Release assets ``draft-release`` downloaded.
    provenance : pathlib.Path
        The verifier's JSON results for carried GitHub assets.

    Returns
    -------
    bool
        Whether any artefact remains to upload.
    """
    decided = state.plan()
    for name, source in sorted(decided.canonical.items()):
        if source is Source.PYPI:
            _require_trusted_pypi(state, name, github_files, provenance)
    carried = {
        name: asset
        for name, source in sorted(decided.canonical.items())
        if source is Source.GITHUB
        and (asset := _prepare_carried_asset(state, name, github_files, provenance))
        is not None
    }

    for name, source in sorted(decided.canonical.items()):
        _apply_pypi_choice(name, source, state.publish / name, carried)
    if not decided.pypi_uploads:
        print("Every artefact is already on PyPI; nothing to publish.")
    return bool(decided.pypi_uploads)


def _bundle_problems(state: State, bundles: pathlib.Path) -> list[str]:
    """Describe every staged bundle the GitHub Release does not hold exactly.

    Returns
    -------
    list[str]
        One message per missing or differing bundle.
    """
    problems = []
    for bundle in sorted(bundles.iterdir()):
        if not bundle.is_file():
            continue
        staged = sha256_of(bundle)
        reported = state.github.get(bundle.name)
        if reported is None:
            problems.append(f"{bundle.name} is missing from the GitHub Release")
        elif reported != staged:
            problems.append(
                f"{bundle.name} differs: staged sha256 {staged}, "
                f"GitHub sha256 {reported}"
            )
    return problems


def verify(state: State, bundles: pathlib.Path) -> list[str]:
    """Describe every artefact or bundle the two destinations disagree on.

    Returns
    -------
    list[str]
        One message per missing, differing, or unattached artefact.
    """
    pypi = {name: file.sha256 for name, file in state.pypi.items()}
    problems = mismatches(local_names(state.publish), pypi, state.github)
    return [*problems, *_bundle_problems(state, bundles)]
