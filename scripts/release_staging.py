"""Stage and verify the release assets PyPI and GitHub exchange.

The canonical-source decisions live in ``scripts/release_assets.py``. This
module applies them: it validates carried GitHub bytes and their provenance,
removes names PyPI already holds, replaces carried bytes only when the record
matches, and checks both destinations agree before the release becomes
visible. The CLI imports it in the job that holds the PyPI credential, so it
stays standard-library-only.
"""

import dataclasses as dc
import enum
import pathlib  # ruff: ignore[typing-only-standard-library-import] - dataclass fields evaluate it.
import shutil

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

        Notes
        -----
        Propagates the read and parse failures of ``read_pypi_index`` and
        ``read_github_assets``.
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

    Notes
    -----
    Propagates ``OSError`` when the staged directory cannot be read and
    ``ReleaseAssetError`` when a staged file name is unsafe.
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
    if name not in state.github:
        return
    github = _require_github_digest(name, state.github[name])
    if github != pypi:
        message = _carried_asset_message(
            name, "PyPI bytes differ from the GitHub asset"
        )
        raise ReleaseAssetError(message)
    _verify_carried_asset(github_files / name, provenance, name, pypi)


class PypiAction(enum.StrEnum):
    """One file operation the PyPI staging applier must perform."""

    REMOVE = "remove"
    COPY = "copy"
    RETAIN = "retain"


@dc.dataclass(frozen=True, slots=True)
class PypiStep:
    """One explicit PyPI staging action and its optional operator notice."""

    action: PypiAction
    name: str
    artefact: pathlib.Path
    source: pathlib.Path | None = None
    notice: str | None = None


@dc.dataclass(frozen=True, slots=True)
class PypiPlan:
    """The file actions and whether anything remains for PyPI."""

    steps: tuple[PypiStep, ...]
    remaining: bool

    def notices(self) -> list[str]:
        """Return the operator notices in step order.

        Returns
        -------
        list[str]
            Non-empty workflow notices for the CLI to print.
        """
        return [step.notice for step in self.steps if step.notice is not None]


def plan_pypi(
    state: State, github_files: pathlib.Path, provenance: pathlib.Path
) -> PypiPlan:
    """Plan the file actions that leave PyPI's missing canonical bytes.

    Returns
    -------
    PypiPlan
        Explicit remove, copy and retain actions. Nothing is mutated.
    """
    decided = state.plan()
    for name, source in sorted(decided.canonical.items()):
        if source is Source.PYPI:
            _require_trusted_pypi(state, name, github_files, provenance)

    steps = []
    for name, source in sorted(decided.canonical.items()):
        artefact = state.publish / name
        if source is Source.PYPI:
            steps.append(
                PypiStep(
                    PypiAction.REMOVE,
                    name,
                    artefact,
                    notice=f"::notice::Skipping {name}: already on PyPI",
                )
            )
        elif source is Source.GITHUB:
            asset = _prepare_carried_asset(state, name, github_files, provenance)
            if asset is None:
                steps.append(
                    PypiStep(
                        PypiAction.RETAIN,
                        name,
                        artefact,
                        notice=(
                            f"::notice::Retaining this run's attested bytes for {name}"
                        ),
                    )
                )
            else:
                steps.append(
                    PypiStep(
                        PypiAction.COPY,
                        name,
                        artefact,
                        source=asset,
                        notice=(
                            "::notice::Uploading verified GitHub Release bytes "
                            f"for {name}"
                        ),
                    )
                )
    return PypiPlan(tuple(steps), bool(decided.pypi_uploads))


def apply_pypi_actions(plan: PypiPlan) -> None:
    """Remove skipped files and copy verified carried bytes into ``publish``."""
    for step in plan.steps:
        if step.action is PypiAction.REMOVE:
            step.artefact.unlink()
        elif step.action is PypiAction.COPY and step.source is not None:
            shutil.copyfile(step.source, step.artefact)


def stage_pypi(
    state: State, github_files: pathlib.Path, provenance: pathlib.Path
) -> bool:
    """Leave in ``publish`` exactly the canonical bytes PyPI lacks.

    This compatibility wrapper plans and applies the actions; callers that
    need notices or a non-mutating view use :func:`plan_pypi` directly.

    Returns
    -------
    bool
        Whether any artefact remains to upload.
    """
    planned = plan_pypi(state, github_files, provenance)
    apply_pypi_actions(planned)
    return planned.remaining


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

    Notes
    -----
    Propagates ``OSError`` when a staged file or bundle cannot be read and
    ``ReleaseAssetError`` when a staged file name is unsafe.
    """
    pypi = {name: file.sha256 for name, file in state.pypi.items()}
    problems = mismatches(local_names(state.publish), pypi, state.github)
    return [*problems, *_bundle_problems(state, bundles)]
