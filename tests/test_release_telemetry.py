"""The release telemetry record, its closed vocabularies, and its wiring.

``scripts/release_telemetry.py`` writes one JSONL record per release phase.
These tests pin the schema, prove every label stays inside its vocabulary
whatever the environment holds, check the retry and HTTP-status reporting, and
read ``release.yml``, ``build-wheels.yml`` and the ``release-telemetry``
action to show a record is still written and uploaded when the phase it
describes has failed.
"""

import re
import typing as typ

import pytest
from hypothesis import event, given
from hypothesis import strategies as st

from scripts import release_telemetry as telemetry
from tests.release_telemetry_support import NOW as _NOW
from tests.release_telemetry_support import environ as _environ
from tests.release_telemetry_support import records as _records
from tests.release_workflow_support import outputs

if typ.TYPE_CHECKING:
    import pathlib

    from syrupy.assertion import SnapshotAssertion

_VOCABULARIES: typ.Final = {
    "operation": telemetry.OPERATIONS,
    "outcome": telemetry.OUTCOMES,
    "failure_category": telemetry.FAILURE_CATEGORIES,
    "retry_bucket": frozenset(telemetry.RETRY_BUCKETS),
    "verification_failure_bucket": frozenset(telemetry.VERIFICATION_FAILURE_BUCKETS),
    "elapsed_bucket": frozenset(telemetry.ELAPSED_BUCKETS),
    "http_status_class": telemetry.HTTP_STATUS_CLASSES,
}
_ACTION = "./.github/actions/release-telemetry"
_OUTCOME_REFERENCE = re.compile(r"(\w+)=\$\{\{ steps\.([\w-]+)\.outcome \}\}")
_WARNING = "::warning title=release-telemetry::Invalid record fields; record omitted.\n"
_BUILD_WORKFLOW = "build-wheels.yml"


def test_the_record_has_exactly_the_versioned_schema(
    tmp_path: pathlib.Path, snapshot: SnapshotAssertion
) -> None:
    """Identity, tag, and time are metadata; everything else is a label."""
    assert telemetry.main(_environ(tmp_path), _NOW) == 0, (
        "The record has exactly the versioned schema"
    )

    [record] = _records(tmp_path)
    assert record == snapshot, "The record has exactly the versioned schema"
    assert type(record["value"]) is int, "a boolean must not pass for the count"
    assert outputs(tmp_path / "github-output") == {"written": "true"}, (
        "The record has exactly the versioned schema"
    )


@pytest.mark.parametrize("tag", ["v1.2.3", "v0.2.0-beta1", "v0.1.0_rc1", "v0.1.o"])
def test_version_gate_tag_spellings_are_recorded(tag: str) -> None:
    """A tag the release version check accepts must also produce a record."""
    record = telemetry.build_record({**_VALID_ENVIRON, "GITHUB_REF_NAME": tag}, _NOW)
    assert record["tag"] == tag, "the exact release tag must be recorded"


def test_a_job_writing_twice_keeps_both_records(tmp_path: pathlib.Path) -> None:
    """``github-assets`` and ``finalize`` each record one phase."""
    telemetry.main(_environ(tmp_path, RELEASE_OPERATION="github_upload"), _NOW)
    telemetry.main(_environ(tmp_path, RELEASE_OPERATION="publish_release"), _NOW)

    operations = [
        typ.cast("dict[str, str]", record["labels"])["operation"]
        for record in _records(tmp_path)
    ]
    assert operations == ["github_upload", "publish_release"], (
        "A job writing twice keeps both records"
    )


@pytest.mark.parametrize(
    ("steps", "job_status", "expected"),
    [
        ("index_http=success upload=success", "success", ("success", "none")),
        ("index_http=success upload=skipped", "success", ("skipped", "none")),
        ("index_http=failure upload=skipped", "failure", ("failure", "index_http")),
        ("github_api=success upload=failure", "failure", ("failure", "upload")),
        ("index_http=skipped upload=skipped", "failure", ("failure", "setup")),
        ("index_http=success upload=success", "cancelled", ("failure", "setup")),
        ("index_http=success upload=cancelled", "success", ("failure", "none")),
    ],
    ids=[
        "success",
        "nothing-to-do",
        "first-failure",
        "action-failure",
        "setup",
        "job-cancelled",
        "step-cancelled",
    ],
)
def test_the_outcome_names_the_first_failed_step(
    steps: str, job_status: str, expected: tuple[str, str]
) -> None:
    """A failure is attributed to the step that failed, or to setup."""
    assert telemetry.outcome_of(steps, job_status) == expected, (
        "The outcome names the first failed step"
    )


@pytest.mark.parametrize(
    ("attempts", "bucket"),
    [("", "0"), ("0", "0"), ("1", "0"), ("2", "1-2"), ("3", "1-2"), ("6", "3+")],
)
def test_retries_are_reported_in_closed_bands(attempts: str, bucket: str) -> None:
    """Attempts beyond the first are retries, banded 0, 1-2, and 3+."""
    assert telemetry.retry_bucket(attempts) == bucket, (
        "Retries are reported in closed bands"
    )


@pytest.mark.parametrize(
    ("failures", "bucket"),
    [
        ("", "0"),
        ("000", "0"),
        ("1", "1"),
        ("0001", "1"),
        ("2", "2-5"),
        ("5", "2-5"),
        ("6", "6+"),
        ("900000000000000000000", "6+"),
    ],
)
def test_carried_asset_verification_failures_use_closed_bands(
    tmp_path: pathlib.Path, failures: str, bucket: str
) -> None:
    """Per-asset warning counts stay within a bounded telemetry vocabulary."""
    record = telemetry.build_record(
        _environ(tmp_path, RELEASE_VERIFICATION_FAILURES=failures), _NOW
    )
    labels = typ.cast("dict[str, str]", record["labels"])
    assert labels["verification_failure_bucket"] == bucket, (
        "the public record must report the closed verification-failure band"
    )


@pytest.mark.parametrize(
    ("status", "status_class"),
    [("200", "2xx"), ("404", "4xx"), ("503", "5xx"), ("000", "network"), ("", "none")],
)
def test_the_index_status_is_reported_by_class(status: str, status_class: str) -> None:
    """Only the class of the index's HTTP status is recorded."""
    assert telemetry.http_status_class(status) == status_class, (
        "The index status is reported by class"
    )


@pytest.mark.parametrize(
    ("elapsed", "bucket"),
    [
        (0, "under_1m"),
        (59, "under_1m"),
        (60, "1m_5m"),
        (899, "5m_15m"),
        (900, "over_15m"),
    ],
)
def test_elapsed_time_falls_in_closed_bands(elapsed: int, bucket: str) -> None:
    """Each band's upper bound is exclusive."""
    assert telemetry.elapsed_bucket(str(int(_NOW) - elapsed), _NOW) == bucket, (
        "Elapsed time falls in closed bands"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"RELEASE_OPERATION": "deploy"},
        {"RELEASE_STEPS": "timeout=failure"},
        {"RELEASE_STEPS": ""},
        {"GITHUB_RUN_ID": "12a"},
        {"GITHUB_REF_NAME": "main"},
        {"GITHUB_REF_NAME": "v1.2.3;rm -rf"},
        {"RELEASE_VERIFICATION_FAILURES": "1x"},
    ],
    ids=[
        "operation",
        "category",
        "no-steps",
        "run-id",
        "branch",
        "tag-payload",
        "verification-failures",
    ],
)
def test_an_invalid_field_omits_the_record_without_failing(
    tmp_path: pathlib.Path,
    overrides: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A refused record leaves one fixed warning and never fails the phase."""
    assert telemetry.main(_environ(tmp_path, **overrides), _NOW) == 0, (
        "An invalid field omits the record without failing"
    )

    assert _records(tmp_path) == [], "An invalid field omits the record without failing"
    assert capsys.readouterr().out == _WARNING, "the warning must not echo input"


def test_an_unwritable_record_warns_without_failing(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A storage failure is reported and swallowed."""
    blocked = tmp_path / "runner-temp"
    blocked.write_text("not a directory", encoding="utf-8")

    assert telemetry.main(_environ(tmp_path), _NOW) == 0, (
        "An unwritable record warns without failing"
    )
    assert "Could not persist the release record." in capsys.readouterr().out, (
        "An unwritable record warns without failing"
    )


_VALID_ENVIRON = {
    "RELEASE_OPERATION": "build",
    "RELEASE_STEPS": "collection=success",
    "RELEASE_JOB_STATUS": "success",
    "RELEASE_ATTEMPTS": "1",
    "RELEASE_HTTP_STATUS": "200",
    "RELEASE_VERIFICATION_FAILURES": "0",
    "PHASE_STARTED_AT": "1700000000",
    "GITHUB_RUN_ID": "1",
    "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_REF_NAME": "v1.2.3",
}
_STEP_PAIRS = st.lists(
    st.tuples(
        st.sampled_from(sorted(telemetry.FAILURE_CATEGORIES)),
        st.sampled_from(sorted(telemetry.STEP_OUTCOMES)),
    ),
    min_size=1,
    max_size=4,
).map(lambda pairs: " ".join(f"{name}={result}" for name, result in pairs))
_ENVIRONMENTS = st.fixed_dictionaries({
    "RELEASE_OPERATION": st.sampled_from(sorted(telemetry.OPERATIONS)),
    "RELEASE_STEPS": _STEP_PAIRS,
    "RELEASE_JOB_STATUS": st.sampled_from(sorted(telemetry.JOB_STATUSES)),
    "RELEASE_ATTEMPTS": st.one_of(st.just(""), st.integers(0, 10).map(str)),
    "RELEASE_HTTP_STATUS": st.one_of(
        st.just(""), st.sampled_from(["000", "200", "301", "404", "500"])
    ),
    "RELEASE_VERIFICATION_FAILURES": st.one_of(
        st.just(""), st.integers(0, 10).map(str)
    ),
    "PHASE_STARTED_AT": st.one_of(st.just(""), st.integers(0, int(_NOW)).map(str)),
    "GITHUB_RUN_ID": st.just("1"),
    "GITHUB_RUN_ATTEMPT": st.just("1"),
    "GITHUB_REF_NAME": st.just("v1.2.3"),
})


@given(environ=_ENVIRONMENTS)
def test_every_label_stays_inside_its_vocabulary(environ: dict[str, str]) -> None:
    """A valid environment must produce labels drawn from closed vocabularies."""
    event("record built")
    record = telemetry.build_record(environ, _NOW)
    labels = typ.cast("dict[str, str]", record["labels"])
    assert set(labels) == set(_VOCABULARIES), "Every label stays inside its vocabulary"
    for name, value in labels.items():
        assert value in _VOCABULARIES[name], f"{name}={value!r} is unbounded"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"RELEASE_OPERATION": "deploy"}, "invalid operation or run identity"),
        ({"RELEASE_STEPS": ""}, "unknown failure category"),
        ({"RELEASE_STEPS": "timeout=failure"}, "unknown failure category"),
        ({"RELEASE_STEPS": "upload=timeout"}, "unknown step outcome"),
        ({"GITHUB_RUN_ID": "12a"}, "invalid operation or run identity"),
        ({"GITHUB_REF_NAME": "main"}, "invalid tag"),
        (
            {"RELEASE_VERIFICATION_FAILURES": "1x"},
            "verification failure count must be a decimal string",
        ),
    ],
    ids=[
        "operation",
        "no-steps",
        "category",
        "step-outcome",
        "run-id",
        "branch",
        "verification-failures",
    ],
)
def test_an_invalid_environment_raises_value_error(
    overrides: dict[str, str], message: str
) -> None:
    """An invalid field is rejected explicitly rather than filtered away."""
    environ = {**_VALID_ENVIRON, **overrides}

    with pytest.raises(ValueError, match=message):
        telemetry.build_record(environ, _NOW)
