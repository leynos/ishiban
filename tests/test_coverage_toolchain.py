"""Static configuration contracts for the coverage publisher toolchains.

This module checks the declared configuration of the Bun toolchain and
locked-install steps in the main coverage workflow. It parses the workflow
YAML and package.json. It asserts exactly one Bun setup step, one
locked-install step and one coverage action, the pinned action reference and
Bun version, the step order, and the absence of if keys on the first two
steps. It validates configuration only and does not run the workflow.

.github/workflows/coverage-main.yml is the subject under test.
.github/workflows/ci.yml is the pull-request lane whose pinned setup action
the test compares against. package.json is the source of the pinned Bun
version.
"""

import json
import pathlib
import typing as typ

import pytest
import yaml

if typ.TYPE_CHECKING:
    import collections.abc as cabc

ROOT = pathlib.Path(__file__).parents[1]


def _coverage_job(
    workflow: str, job_name: str
) -> tuple[dict[str, typ.Any], dict[str, typ.Any], dict[str, typ.Any]]:
    """Load one workflow's coverage action; for example, inspect main.

    Returns
    -------
    tuple[dict, dict, dict]
        The workflow, selected job, and pinned coverage action.
    """
    definition = yaml.safe_load(
        (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    )
    job = definition["jobs"][job_name]
    action = next(
        step
        for step in job["steps"]
        if step.get("uses", "").startswith(
            "leynos/shared-actions/.github/actions/generate-coverage@"
        )
    )
    return definition, job, action


def _matching_step_indices(
    steps: list[dict[str, typ.Any]],
    is_match: cabc.Callable[[dict[str, typ.Any]], bool],
) -> list[int]:
    """Return every matching index; equal-valued steps must not collapse.

    Returns
    -------
    list[int]
        Indices of matching steps in workflow order.
    """
    return [index for index, step in enumerate(steps) if is_match(step)]


def _runs_js_install(step: dict[str, typ.Any]) -> bool:
    """Accept either repository entry point for installing locked dependencies.

    Returns
    -------
    bool
        Whether the step runs a locked JavaScript dependency install.
    """
    commands = {line.strip() for line in step.get("run", "").splitlines()}
    return bool(commands & {"make install-js", "bun install --frozen-lockfile"})


def _step_indices_using(
    steps: list[dict[str, typ.Any]], action_prefix: str
) -> list[int]:
    """Return indices of steps whose action reference starts with a prefix.

    Returns
    -------
    list[int]
        Indices of matching steps in workflow order.
    """
    return [
        index
        for index, step in enumerate(steps)
        if step.get("uses", "").startswith(action_prefix)
    ]


def _workflow_steps(workflow: str, job_name: str) -> list[dict[str, typ.Any]]:
    """Load one workflow job's ordered steps.

    Returns
    -------
    list[dict]
        The job's step mappings in workflow order.
    """
    definition = yaml.safe_load(
        (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    )
    return definition["jobs"][job_name]["steps"]


def _declared_bun_version() -> str:
    """Read the Bun version pinned by package.json.

    Returns
    -------
    str
        The version following the bun@ package-manager prefix.
    """
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    return package["packageManager"].removeprefix("bun@")


def test_main_coverage_workflow_declares_bun_before_coverage() -> None:
    """The main coverage workflow must declare Bun before generating coverage."""
    steps = _workflow_steps("coverage-main.yml", "coverage-upload")
    ci_steps = _workflow_steps("ci.yml", "lint-test")

    bun_indices = _step_indices_using(steps, "oven-sh/setup-bun@")
    ci_bun_indices = _step_indices_using(ci_steps, "oven-sh/setup-bun@")
    install_indices = _matching_step_indices(steps, _runs_js_install)
    coverage_indices = _step_indices_using(
        steps, "leynos/shared-actions/.github/actions/generate-coverage@"
    )

    assert len(bun_indices) == 1, "Main coverage must provision Bun exactly once."
    assert len(ci_bun_indices) == 1, "CI must pin exactly one Bun setup."
    assert len(install_indices) == 1, (
        "Main coverage must install locked JavaScript dependencies exactly once."
    )
    assert len(coverage_indices) == 1, (
        "The main publisher must contain exactly one coverage action."
    )

    bun_step = steps[bun_indices[0]]
    install_step = steps[install_indices[0]]
    assert bun_step["uses"] == ci_steps[ci_bun_indices[0]]["uses"], (
        "Main coverage must use the same pinned setup-bun reference as CI."
    )
    assert bun_step["with"]["bun-version"] == _declared_bun_version(), (
        "Main coverage must use the Bun version declared by package.json."
    )
    assert bun_step.get("name") == "Set up Bun", (
        "The Bun setup step must be identifiable by name."
    )
    assert install_step.get("name") == "Install JavaScript dependencies", (
        "The locked dependency install must be identifiable by name."
    )
    assert bun_indices[0] < install_indices[0] < coverage_indices[0], (
        "Bun and its locked dependencies must be ready before coverage runs."
    )
    assert "if" not in bun_step, "Bun setup must run unconditionally."
    assert "if" not in install_step, "Dependency installation must run unconditionally."


@pytest.mark.parametrize(
    ("workflow", "job"),
    [("ci.yml", "lint-test"), ("coverage-main.yml", "coverage-upload")],
    ids=["pull-request", "main-publisher"],
)
def test_coverage_lanes_share_instrumentation_contract(workflow: str, job: str) -> None:
    """Compatible serial instrumentation retains the existing ratchet and scope."""
    _, _, step = _coverage_job(workflow, job)
    workers = step["with"]["pytest-workers"]
    assert isinstance(workers, str), "The action worker input must be a string."
    assert not workers, "Dynamic migrations require the verified serial coverage path."
    assert step["with"]["with-ratchet"] == "true", (
        "The coverage ratchet must remain enabled."
    )
    assert "python-source" not in step["with"], (
        "The authorized baseline reset must not silently change measurement scope."
    )
    assert step["env"]["UV_CONSTRAINT"] == (
        "${{ github.workspace }}/.github/coverage-constraints.txt"
    ), "Both publishers must constrain the coverage action's separate pip install."
    assert (
        "error:Unable to activate pytest branch coverage"
        in step["env"]["PYTHONWARNINGS"]
    ), "Unsupported pytest hooks must fail instead of losing instrumentation."


def test_coverage_dependencies_pin_the_verified_compatible_versions() -> None:
    """The measured version tuple must survive the action's dependency installation."""
    requirements = set(
        (ROOT / ".github" / "coverage-constraints.txt")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    assert {
        "pytest==9.1.0",
        "slipcover==1.1.0",
        "pytest-xdist==3.8.0",
        "coverage==7.17.2",
    } <= requirements, (
        "Coverage baseline and publisher must use the verified version tuple."
    )


def test_main_coverage_publishes_a_baseline_for_main_dispatch() -> None:
    """A manual main run must establish the PR baseline after an automerge."""
    definition, job, action = _coverage_job("coverage-main.yml", "coverage-upload")
    triggers = definition.get("on", definition.get(True))
    assert "workflow_dispatch" in triggers, (
        "Automerge needs a manual main publisher when its token suppresses push CI."
    )
    assert "push" in triggers, (
        "Automerge needs a manual main publisher when its token suppresses push CI."
    )
    assert job["if"] == "${{ github.ref == 'refs/heads/main' }}", (
        "A manual dispatch from a feature branch must not publish its coverage as main."
    )
    assert action["with"]["publish-baseline"] == "always", (
        "The shared action must save the measured baseline on manual main runs."
    )
    _, _, pr_action = _coverage_job("ci.yml", "lint-test")
    assert "publish-baseline" not in pr_action["with"], (
        "Pull-request measurements must never overwrite main's baseline."
    )


@pytest.mark.parametrize(
    ("workflow", "job_name", "event_context", "expected_policy"),
    [
        (
            "coverage-main.yml",
            "coverage-upload",
            ("push", "refs/heads/main"),
            "publish",
        ),
        (
            "coverage-main.yml",
            "coverage-upload",
            ("workflow_dispatch", "refs/heads/main"),
            "publish",
        ),
        (
            "coverage-main.yml",
            "coverage-upload",
            ("workflow_dispatch", "refs/heads/feature"),
            "skip",
        ),
        ("ci.yml", "lint-test", ("pull_request", "refs/pull/9/merge"), "skip"),
    ],
    ids=["push-main", "dispatch-main", "dispatch-feature", "pull-request"],
)
def test_coverage_publisher_event_and_ref_matrix(
    workflow: str,
    job_name: str,
    event_context: tuple[str, str],
    expected_policy: str,
) -> None:
    """Only eligible main events may publish the measured PR baseline."""
    event, reference = event_context
    definition, job, action = _coverage_job(workflow, job_name)
    triggers = definition.get("on", definition.get(True))
    is_main_guard_satisfied = job.get("if") is None or reference == "refs/heads/main"
    does_action_publish = action["with"].get("publish-baseline") == "always"
    is_publisher = event in triggers and is_main_guard_satisfied and does_action_publish
    actual_policy = "publish" if is_publisher else "skip"
    assert actual_policy == expected_policy, (
        f"{workflow} must honour the {event} event at {reference} publisher policy."
    )
