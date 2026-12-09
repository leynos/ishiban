"""Run-script safety: no workflow pastes a template value into a shell.

Values reach a shell through ``env``. The one reviewed exception is the shared
CV-005 credential check in ``coverage-main.yml``, which renders only ``true``
or ``false`` and must read the secret there rather than through an ``env``
value.
"""

import typing as typ

import yaml

from tests.release_workflow_support import ROOT, WORKFLOW, job, jobs

if typ.TYPE_CHECKING:
    import collections.abc as cabc

#: The `id` of the one reviewed shell expansion in the repository, and its
#: whole command.
CREDENTIAL_CHECK_ID: typ.Final = "codescene-token"
CREDENTIAL_CHECK_COMMAND: typ.Final = (
    'echo "available=${{ secrets.CS_ACCESS_TOKEN != \'\' }}" >> "$GITHUB_OUTPUT"'
)
_ALLOWED_EXPANSIONS: typ.Final = frozenset({
    ("coverage-main.yml", CREDENTIAL_CHECK_ID, CREDENTIAL_CHECK_COMMAND)
})


def _run_scripts(
    document: object, where: str
) -> cabc.Iterator[tuple[str, dict[str, object]]]:
    """Yield every mapping that declares a ``run`` script, with its location.

    Yields
    ------
    cabc.Iterator[tuple[str, dict[str, object]]]
        Each produced value.
    """
    match document:
        case dict() as mapping:
            if isinstance(mapping.get("run"), str):
                yield where, typ.cast("dict[str, object]", mapping)
            for key, value in mapping.items():
                yield from _run_scripts(value, f"{where}.{key}")
        case list() as items:
            for index, value in enumerate(items):
                yield from _run_scripts(value, f"{where}[{index}]")
        case _:
            return


def _expansions_in(name: str, document: object) -> list[str]:
    """Return each ``run`` script location in ``document`` that expands ``${{``.

    Returns
    -------
    list[str]
        The requested values.
    """
    return [
        where
        for where, holder in _run_scripts(document, name)
        if "${{" in typ.cast("str", holder["run"])
        and (name, holder.get("id"), typ.cast("str", holder["run"]).strip())
        not in _ALLOWED_EXPANSIONS
    ]


def _ci_documents() -> dict[str, object]:
    """Parse every workflow and composite action in the repository.

    Returns
    -------
    dict[str, object]
        The mapped values.
    """
    workflows = ROOT / ".github" / "workflows"
    actions = ROOT / ".github" / "actions"
    paths = [
        *sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]),
        *sorted([*actions.glob("*/action.yml"), *actions.glob("*/action.yaml")]),
    ]
    return {
        (
            path.name
            if path.parent.name == "workflows"
            else path.relative_to(ROOT).as_posix()
        ): yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in paths
    }


def test_no_run_script_expands_a_template_expression() -> None:
    """Values reach a shell through ``env``, never by pasting into the script."""
    documents = _ci_documents()
    scanned = sum(
        len(list(_run_scripts(document, name))) for name, document in documents.items()
    )
    assert scanned > 20, "the scan must reach the repository's run scripts"
    findings = [
        where
        for name, document in documents.items()
        for where in _expansions_in(name, document)
    ]
    assert not findings, f"route these values through env: {findings}"


def test_the_expansion_scan_discriminates() -> None:
    """The scan flags pasted values and admits only the one reviewed exception."""
    flagged = {"steps": [{"run": 'echo "${{ inputs.target }}"'}]}
    allowed = {"steps": [{"env": {"T": "${{ inputs.t }}"}, "run": 'echo "$T"'}]}
    exception = {
        "steps": [{"id": CREDENTIAL_CHECK_ID, "run": CREDENTIAL_CHECK_COMMAND}]
    }
    assert _expansions_in("x.yml", flagged), "The expansion scan discriminates"
    assert not _expansions_in("x.yml", allowed), "The expansion scan discriminates"
    assert not _expansions_in("coverage-main.yml", exception), (
        "The expansion scan discriminates"
    )
    assert _expansions_in("other.yml", exception), "The expansion scan discriminates"


def test_nothing_is_ever_overwritten_and_pypi_holds_no_github_token() -> None:
    """No script clobbers an asset, and the PyPI job cannot touch GitHub."""
    scripts = [
        typ.cast("str", item["run"])
        for name in jobs(WORKFLOW)
        for item in typ.cast(
            "list[dict[str, object]]", job(WORKFLOW, name).get("steps", [])
        )
        if isinstance(item.get("run"), str)
    ]
    assert scripts, "the scan must reach the release scripts"
    assert not any("--clobber" in script for script in scripts), (
        "Nothing is ever overwritten and pypi holds no github token"
    )
    document = typ.cast(
        "dict[str, object]",
        yaml.safe_load((ROOT / ".github" / "workflows" / WORKFLOW).read_text()),
    )
    surface = str(job(WORKFLOW, "publish-pypi")) + str(document.get("env", {}))
    for spelling in ("GH_TOKEN", "GITHUB_TOKEN", "github.token"):
        assert spelling not in surface, (
            "the job holding the PyPI credential must not use a GitHub token"
        )
