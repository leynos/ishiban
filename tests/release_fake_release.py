"""Controlled GitHub Release and PyPI state for the release tests.

The fake release records asset bytes, per-asset digests and approval records
so the checked-in workflow steps can reconcile them without network access.
"""

import dataclasses as dc
import hashlib
import json
import os
import pathlib  # ruff: ignore[typing-only-standard-library-import] - dataclass fields evaluate it.
import shlex
import sys

from tests.release_workflow_support import FAKE_TOOLS, ROOT, install_tool

_DEFAULT_TAG = "v1.2.3"
_DEFAULT_REPOSITORY = "leynos/ishiban"
_DEFAULT_SIGNER_WORKFLOW = f"{_DEFAULT_REPOSITORY}/.github/workflows/release.yml"
#: The commit the fake tag names. ``finalize`` pins this value with
#: ``--source-digest``, so only bytes attested for this commit qualify.
_DEFAULT_SHA = "a" * 40
_DEFAULT_PREDICATE = "https://slsa.dev/provenance/v1"


@dc.dataclass(frozen=True, slots=True)
class AttestationOverrides:
    """Optional identity fields that a fake build attestation can override."""

    subject_name: str | None = None
    sha256: str | None = None
    repository: str = _DEFAULT_REPOSITORY
    signer_workflow: str = _DEFAULT_SIGNER_WORKFLOW
    source_ref: str = f"refs/tags/{_DEFAULT_TAG}"
    source_digest: str = _DEFAULT_SHA
    predicate_type: str = _DEFAULT_PREDICATE
    self_hosted: bool = False


@dc.dataclass(frozen=True, slots=True)
class FakeRelease:
    """Fake release state, with metadata overrides separate from asset bytes.

    ``reported_digests`` changes release metadata, not files or attestations.
    """

    root: pathlib.Path
    reported_digests: dict[str, str] = dc.field(default_factory=dict)

    @property
    def github(self) -> pathlib.Path:
        """The directory holding one file per release asset.

        Returns
        -------
        pathlib.Path
            The filesystem path.
        """
        return self.root / "github-assets"

    @property
    def pypi(self) -> pathlib.Path:
        """The directory holding one file per PyPI file.

        Returns
        -------
        pathlib.Path
            The filesystem path.
        """
        return self.root / "pypi-files"

    @property
    def attestations(self) -> pathlib.Path:
        """The JSON file holding the fake repository's build attestations.

        Returns
        -------
        pathlib.Path
            The filesystem path.
        """
        return self.root / "attestations.json"

    def add_attestation(
        self,
        asset: pathlib.Path,
        overrides: AttestationOverrides | None = None,
    ) -> None:
        """Record a fake attestation, defaulting to the approved release identity."""
        overrides = overrides or AttestationOverrides()
        records = json.loads(self.attestations.read_text(encoding="utf-8"))
        records.append({
            "subject_name": overrides.subject_name
            if overrides.subject_name is not None
            else asset.name,
            "sha256": overrides.sha256
            if overrides.sha256 is not None
            else hashlib.sha256(asset.read_bytes()).hexdigest(),
            "repository": overrides.repository,
            "signer_workflow": overrides.signer_workflow,
            "source_ref": overrides.source_ref,
            "source_digest": overrides.source_digest,
            "predicate_type": overrides.predicate_type,
            "self_hosted": overrides.self_hosted,
        })
        self.attestations.write_text(json.dumps(records), encoding="utf-8")

    def attest_approved(self, asset: pathlib.Path) -> None:
        """Record the approved build attestation for ``asset``'s current bytes.

        This is the evidence an earlier run of the same tag stored: the
        repository, ``release.yml``, the tag ref, the triggering commit, and
        the SLSA v1 predicate.
        """
        self.add_attestation(asset, AttestationOverrides())

    def attest_pypi_holdings(self) -> None:
        """Approve every file PyPI holds as this tag's attested build."""
        for path in sorted(self.pypi.iterdir()):
            self.attest_approved(path)

    def env(self, **extra: str) -> dict[str, str]:
        """Return the environment that routes ``gh`` and ``curl`` to the fakes.

        Returns
        -------
        dict[str, str]
            The mapped values.
        """
        python_path = os.pathsep.join(
            filter(None, (str(ROOT), os.environ.get("PYTHONPATH", "")))
        )
        return {
            "PATH": os.pathsep.join((str(self.root / "tools"), os.defpath)),
            "PYTHONPATH": python_path,
            "FAKE_GITHUB_ASSETS": str(self.github),
            "FAKE_GITHUB_DIGEST_OVERRIDES": json.dumps(self.reported_digests),
            "FAKE_PYPI_FILES": str(self.pypi),
            "FAKE_ATTESTATIONS": str(self.attestations),
            "FAKE_ATTEST_FAIL": "",
            "FAKE_ATTEST_FAIL_COUNT": "0",
            "FAKE_GH_VERSION": "2.102.0",
            "FAKE_CALLS": str(self.root / "calls.jsonl"),
            "GITHUB_OUTPUT": str(self.root / "github-output"),
            "GITHUB_REF": f"refs/tags/{_DEFAULT_TAG}",
            "GITHUB_REF_NAME": _DEFAULT_TAG,
            "GITHUB_SHA": _DEFAULT_SHA,
            "GITHUB_REPOSITORY": _DEFAULT_REPOSITORY,
            "GH_REPO": _DEFAULT_REPOSITORY,
            **extra,
        }

    def calls(self, tool: str) -> list[list[str]]:
        """Return the argument vectors ``tool`` was called with, in order.

        Returns
        -------
        list[list[str]]
            The requested values.
        """
        log = self.root / "calls.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [call[1:] for call in map(json.loads, lines) if call[0] == tool]


def fake_release(root: pathlib.Path) -> FakeRelease:
    """Install ``gh``, ``curl``, ``python3``, and a no-op ``sleep`` under ``root``.

    Returns
    -------
    FakeRelease
        The fake destinations with empty holdings.
    """
    tools = root / "tools"
    executable = shlex.quote(str(sys.executable))
    tools_module = shlex.quote(str(FAKE_TOOLS))
    for tool in ("gh", "curl"):
        install_tool(tools, tool, f'exec {executable} {tools_module} {tool} "$@"')
    install_tool(tools, "python3", f'exec {executable} "$@"')
    install_tool(tools, "sleep", ":")
    fake = FakeRelease(root)
    fake.github.mkdir(parents=True, exist_ok=True)
    fake.pypi.mkdir(parents=True, exist_ok=True)
    fake.attestations.write_text("[]", encoding="utf-8")
    return fake
