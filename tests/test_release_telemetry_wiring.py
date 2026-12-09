"""Wiring of the release telemetry record into the workflows and the action.

The writer's schema and vocabularies are covered by
``tests/test_release_telemetry.py``. This module proves the checked-in
workflows call it at every phase, fail open, and upload one record per job and
attempt, and that the composite action persists a failed phase.
"""

import re
import typing as typ

import pytest
import yaml

from scripts import release_telemetry as telemetry
from tests.release_telemetry_support import VOCABULARIES, environ, records
from tests.release_workflow_support import (
    ROOT,
    WORKFLOW,
    jobs,
    run_bash,
    step_script,
)

if typ.TYPE_CHECKING:
    import pathlib

    from syrupy.assertion import SnapshotAssertion

_ACTION = "./.github/actions/release-telemetry"
_OUTCOME_REFERENCE = re.compile(r"(\w+)=\$\{\{ steps\.([\w-]+)\.outcome \}\}")
_BUILD_WORKFLOW = "build-wheels.yml"


def _telemetry_steps(workflow: str, job_name: str) -> list[dict[str, object]]:
    """Return one job's telemetry steps, in order.

    Returns
    -------
    list[dict[str, object]]
        The requested values.
    """
    declared = typ.cast("list[dict[str, object]]", jobs(workflow)[job_name]["steps"])
    return [item for item in declared if item.get("uses") == _ACTION]


def _assert_outcome_references_are_known(
    job_name: str, declared_steps: str, ids: set[object]
) -> None:
    """Assert every ``category=outcome`` reference names a real, closed pair."""
    assert not _OUTCOME_REFERENCE.sub("", declared_steps).strip(), (
        f"{job_name} must list only category=outcome pairs"
    )
    for category, step_id in _OUTCOME_REFERENCE.findall(declared_steps):
        assert category in telemetry.FAILURE_CATEGORIES, (
            f"{job_name} references unknown failure category {category!r}"
        )
        assert step_id in ids, f"{job_name} has no step {step_id!r}"


def _assert_records_on_every_outcome(
    job_name: str, item: dict[str, object], ids: set[object]
) -> str:
    """Assert one telemetry step fails open and reports a real operation.

    Returns
    -------
    str
        The resolved string.
    """
    assert item["if"] == "${{ !cancelled() }}", "a failed phase must record"
    assert item["continue-on-error"] is True, "telemetry must fail open"
    declared = typ.cast("dict[str, object]", item["with"])
    assert declared["job-status"] == "${{ job.status }}", (
        f"{job_name} must report the job's own status"
    )
    _assert_outcome_references_are_known(
        job_name, typ.cast("str", declared["steps"]), ids
    )
    return typ.cast("str", declared["operation"])


def test_every_release_phase_records_even_when_it_fails() -> None:
    """Each phase is recorded once, after its steps, unless the run is cancelled."""
    recorded = []
    for job_name, declared in jobs(WORKFLOW).items():
        if "steps" not in declared:
            continue
        ids = {
            item.get("id")
            for item in typ.cast("list[dict[str, object]]", declared["steps"])
        }
        declared_steps = typ.cast("list[dict[str, object]]", declared["steps"])
        found = _telemetry_steps(WORKFLOW, job_name)
        assert found, f"{job_name} must record its phase"
        assert declared_steps[-1] == found[-1], "the record must come last"
        assert (
            typ.cast("dict[str, object]", found[-1]["with"]).get("upload", "true")
            == "true"
        ), "Every release phase records even when it fails"
        assert all(
            typ.cast("dict[str, object]", item["with"])["upload"] == "false"
            for item in found[:-1]
        ), "Every release phase records even when it fails"
        recorded.extend(
            _assert_records_on_every_outcome(job_name, item, ids) for item in found
        )
    assert sorted(recorded) == sorted(telemetry.OPERATIONS - {"build"}), (
        "the build phase records inside the reusable build workflow"
    )


def test_the_build_workflow_records_its_phase() -> None:
    """The reusable build reports its own outcome before handing artefacts on."""
    declared = typ.cast(
        "list[dict[str, object]]", jobs(_BUILD_WORKFLOW)["build"]["steps"]
    )
    found = [item for item in declared if item.get("uses") == _ACTION]
    assert found, "the build workflow must record its phase"
    assert declared[-1] == found[-1], "the build record must come last"
    written = typ.cast("dict[str, object]", found[-1]["with"])
    assert written["operation"] == "build", "The build workflow records its phase"
    assert written.get("upload", "true") == "true", (
        "The build workflow records its phase"
    )


def _action() -> dict[str, object]:
    """Parse the release-telemetry composite action.

    Returns
    -------
    dict[str, object]
        The mapped values.
    """
    path = ROOT / ".github" / "actions" / "release-telemetry" / "action.yml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return typ.cast("dict[str, object]", document)


def test_the_action_writes_fail_open_and_uploads_for_ninety_days(
    snapshot: SnapshotAssertion,
) -> None:
    """The record is kept per job and attempt, and nothing it does gates."""
    inputs = typ.cast("dict[str, object]", _action()["inputs"])
    assert (
        typ.cast("dict[str, object]", inputs["verification-failures"])["default"] == "0"
    ), "The action writes fail open and uploads for ninety days"
    runs = typ.cast("dict[str, object]", _action()["runs"])
    write, upload, warn = typ.cast("list[dict[str, object]]", runs["steps"])
    assert write["continue-on-error"] is True, (
        "The action writes fail open and uploads for ninety days"
    )
    assert (
        typ.cast("dict[str, object]", write["env"])["RELEASE_VERIFICATION_FAILURES"]
        == "${{ inputs.verification-failures }}"
    ), "The action writes fail open and uploads for ninety days"
    assert upload["continue-on-error"] is True, (
        "The action writes fail open and uploads for ninety days"
    )
    assert upload["if"] == "${{ !cancelled() && inputs.upload == 'true' }}", (
        "The action writes fail open and uploads for ninety days"
    )
    assert upload["with"] == snapshot, (
        "The action writes fail open and uploads for ninety days"
    )
    assert "steps.write.outcome == 'failure'" in typ.cast("str", warn["if"]), (
        "The action writes fail open and uploads for ninety days"
    )


def _run_and_read_record(
    script: str, tmp_path: pathlib.Path, environment: dict[str, str]
) -> tuple[dict[str, object], dict[str, str]]:
    """Run one telemetry script and return its single record and labels.

    Returns
    -------
    tuple[dict[str, object], dict[str, str]]
        The decoded record and its labels.
    """
    completed = run_bash(script, tmp_path, environment)
    assert completed.returncode == 0, completed.stderr
    [record] = records(tmp_path)
    return record, typ.cast("dict[str, str]", record["labels"])


def test_the_action_records_a_failed_phase(tmp_path: pathlib.Path) -> None:
    """The action's own script persists a failure record."""
    runs = typ.cast("dict[str, object]", _action()["runs"])
    write = typ.cast("list[dict[str, object]]", runs["steps"])[0]
    environment = environ(
        tmp_path,
        GITHUB_WORKSPACE=str(ROOT),
        RELEASE_STEPS="index_http=success digest_mismatch=failure upload=skipped",
        RELEASE_JOB_STATUS="failure",
    )

    _, labels = _run_and_read_record(
        typ.cast("str", write["run"]), tmp_path, environment
    )

    assert (labels["outcome"], labels["failure_category"]) == (
        "failure",
        "digest_mismatch",
    ), "The action records a failed phase"


def test_a_failed_checkout_still_leaves_a_telemetry_record() -> None:
    """Every recording job has an inline fallback for a failed checkout."""
    for workflow in (WORKFLOW, _BUILD_WORKFLOW):
        for job_name, declared in jobs(workflow).items():
            steps = typ.cast("list[dict[str, object]]", declared.get("steps", []))
            if not any(item.get("uses") == _ACTION for item in steps):
                continue
            names = [item.get("name") for item in steps]
            assert "Record a checkout failure" in names, (
                f"{workflow}:{job_name} must record a checkout failure"
            )
            assert "Upload checkout-failure telemetry" in names, (
                f"{workflow}:{job_name} must upload a checkout-failure record"
            )
            record = steps[names.index("Record a checkout failure")]
            upload = steps[names.index("Upload checkout-failure telemetry")]
            expected = "${{ failure() && steps.checkout.outcome == 'failure' }}"
            assert record["if"] == expected, (
                f"{workflow}:{job_name} must scope the fallback to checkout failure"
            )
            assert upload["if"] == expected, (
                f"{workflow}:{job_name} must scope the fallback upload"
            )
            assert record["continue-on-error"] is True, (
                f"{workflow}:{job_name} telemetry must fail open"
            )
            assert upload["continue-on-error"] is True, (
                f"{workflow}:{job_name} telemetry must fail open"
            )
            assert next(item for item in steps if item.get("id") == "checkout"), (
                f"{workflow}:{job_name} must identify its checkout step"
            )


def _recording_jobs() -> list[tuple[str, str]]:
    """Return every workflow and job that records a release phase.

    Returns
    -------
    list[tuple[str, str]]
        The workflow file and job name pairs.
    """
    pairs = []
    for workflow in (WORKFLOW, _BUILD_WORKFLOW):
        for job_name, declared in jobs(workflow).items():
            steps = typ.cast("list[dict[str, object]]", declared.get("steps", []))
            if any(item.get("uses") == _ACTION for item in steps):
                pairs.append((workflow, job_name))
    return pairs


@pytest.mark.parametrize(("workflow", "job_name"), _recording_jobs())
def test_the_checkout_failure_record_is_schema_valid(
    tmp_path: pathlib.Path, workflow: str, job_name: str
) -> None:
    """Every fallback writes one record with the writer's labels and values."""
    declared = typ.cast("list[dict[str, object]]", jobs(workflow)[job_name]["steps"])
    step = next(
        item for item in declared if item.get("name") == "Record a checkout failure"
    )
    operation = typ.cast("dict[str, str]", step["env"])["TELEMETRY_OPERATION"]
    script = step_script(job_name, "Record a checkout failure", workflow=workflow)
    environment = environ(tmp_path, TELEMETRY_OPERATION=operation)

    record, labels = _run_and_read_record(script, tmp_path, environment)

    assert record["schema_version"] == telemetry.SCHEMA_VERSION, (
        "the fallback record must use the current schema"
    )
    assert set(labels) == set(VOCABULARIES), "the fallback labels must be bounded"
    for name, value in labels.items():
        assert value in VOCABULARIES[name], f"{name}={value!r} is unbounded"
    assert labels["operation"] == operation, "the fallback must name its phase"
    assert (labels["outcome"], labels["failure_category"]) == (
        "failure",
        "setup",
    ), "the fallback must report a checkout failure"
    assert record["run_id"] == environment["GITHUB_RUN_ID"], (
        "the fallback must retain the run identity"
    )
    assert record["run_attempt"] == environment["GITHUB_RUN_ATTEMPT"], (
        "the fallback must retain the run attempt"
    )
    assert record["tag"] == environment["GITHUB_REF_NAME"], (
        "the fallback must retain the release tag"
    )
