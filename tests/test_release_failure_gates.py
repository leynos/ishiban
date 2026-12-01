"""Guard the release workflow's default failure gates."""

from tests.release_workflow_support import WORKFLOW, job, step


def test_pypi_staging_failure_stops_the_job() -> None:
    """A failed staging step must stop the PyPI publisher."""
    staging = step("publish-pypi", "Skip artefacts already on PyPI")

    assert "continue-on-error" not in staging, (
        "failed PyPI staging must stop the publisher"
    )


def test_release_publication_requires_successful_dependencies() -> None:
    """The finalize job must retain GitHub's default needs-success gate."""
    release = job(WORKFLOW, "finalize")

    assert "if" not in release, "finalize must require its dependencies to succeed"
