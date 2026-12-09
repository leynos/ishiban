"""Shared environment and record fixtures for the release telemetry tests."""

import json
import typing as typ

from scripts import release_telemetry as telemetry

if typ.TYPE_CHECKING:
    import pathlib

NOW = 1_800_000_000.0

#: The closed vocabulary for every label the writer emits.
VOCABULARIES: typ.Final = {
    "operation": telemetry.OPERATIONS,
    "outcome": telemetry.OUTCOMES,
    "failure_category": telemetry.FAILURE_CATEGORIES,
    "retry_bucket": frozenset(telemetry.RETRY_BUCKETS),
    "verification_failure_bucket": frozenset(telemetry.VERIFICATION_FAILURE_BUCKETS),
    "elapsed_bucket": frozenset(telemetry.ELAPSED_BUCKETS),
    "http_status_class": telemetry.HTTP_STATUS_CLASSES,
}


def environ(tmp_path: pathlib.Path, **overrides: str) -> dict[str, str]:
    """Return a valid writer environment with ``overrides`` applied.

    Returns
    -------
    dict[str, str]
        The release writer's environment.
    """
    return {
        "RELEASE_OPERATION": "publish_pypi",
        "RELEASE_STEPS": "index_http=success digest_mismatch=success upload=success",
        "RELEASE_JOB_STATUS": "success",
        "RELEASE_ATTEMPTS": "1",
        "RELEASE_HTTP_STATUS": "200",
        "RELEASE_VERIFICATION_FAILURES": "0",
        "PHASE_STARTED_AT": str(int(NOW) - 30),
        "GITHUB_RUN_ID": "123456789",
        "GITHUB_RUN_ATTEMPT": "2",
        "GITHUB_REF_NAME": "v0.2.0-beta1",
        "RUNNER_TEMP": str(tmp_path / "runner-temp"),
        "GITHUB_OUTPUT": str(tmp_path / "github-output"),
        **overrides,
    }


def records(tmp_path: pathlib.Path) -> list[dict[str, object]]:
    """Return every record the writer persisted under ``tmp_path``.

    Returns
    -------
    list[dict[str, object]]
        The decoded JSONL records, in write order.
    """
    path = tmp_path / "runner-temp" / "release-telemetry" / "records.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
