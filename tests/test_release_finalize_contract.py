"""Release handoff and finalize contracts of the tag workflow."""

import typing as typ

from tests.release_workflow_support import WORKFLOW, job, jobs, step_script


def test_artefact_handoffs_replace_on_a_full_rerun() -> None:
    """A full rerun must not collide with an earlier attempt's artefacts."""
    uploads = [
        item
        for name in jobs(WORKFLOW)
        for item in typ.cast(
            "list[dict[str, object]]", job(WORKFLOW, name).get("steps", [])
        )
        if str(item.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    assert uploads, "the workflow must hand artefacts between jobs"
    for item in uploads:
        inputs = typ.cast("dict[str, object]", item["with"])
        assert inputs["overwrite"] is True, (
            f"{inputs['name']} must be replaceable on a full rerun"
        )


def test_github_assets_does_not_read_the_draft_artefact() -> None:
    """The GitHub asset job reads live release state, not the snapshot."""
    downloads = [
        typ.cast("dict[str, object]", item["with"]).get("name")
        for item in typ.cast(
            "list[dict[str, object]]", job(WORKFLOW, "github-assets")["steps"]
        )
        if str(item.get("uses", "")).startswith("actions/download-artifact@")
    ]
    assert "release-github-state" not in downloads, (
        "github-assets must not download an artefact it never reads"
    )


def test_every_publication_step_rechecks_the_live_tag_commit() -> None:
    """A tag moved during the run must not publish another commit's bytes."""
    for name in ("version", "publish-pypi", "github-assets", "finalize"):
        script = step_script(name, "Verify the tag still names this commit")
        for fragment in ("git ls-remote", "^{}", "${GITHUB_SHA}"):
            assert fragment in script, f"{name} must compare the live tag commit"
    steps = typ.cast("list[dict[str, object]]", job(WORKFLOW, "finalize")["steps"])
    names = [item.get("name") for item in steps]
    assert names.index("Verify the tag still names this commit") < names.index(
        "Publish the GitHub Release"
    ), "finalize must recheck the tag immediately before publishing"


def test_asset_reconciliation_uses_the_original_release_dist_artefact() -> None:
    """PyPI's removal step cannot shrink another job's artefact inventory."""
    for name in ("github-assets", "finalize"):
        downloads = [
            typ.cast("dict[str, object]", item["with"]).get("name")
            for item in typ.cast(
                "list[dict[str, object]]", job(WORKFLOW, name)["steps"]
            )
            if str(item.get("uses", "")).startswith("actions/download-artifact@")
        ]
        assert "release-dist" in downloads, (
            f"{name} must rebuild from the full distribution set"
        )
    uploads = [
        item
        for item in typ.cast(
            "list[dict[str, object]]", job(WORKFLOW, "publish-pypi")["steps"]
        )
        if str(item.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    assert [
        item
        for item in uploads
        if item.get("name") != "Upload checkout-failure telemetry"
    ] == [], "publish-pypi must not hand on a post-removal inventory"


def test_finalize_rechecks_the_live_draft_before_publishing() -> None:
    """The publication decision must use a fresh asset listing."""
    steps = typ.cast("list[dict[str, object]]", job(WORKFLOW, "finalize")["steps"])
    names = [item.get("name") for item in steps]
    assert names.index("Recheck the live release assets") < names.index(
        "Publish the GitHub Release"
    ), "the live draft must be checked immediately before publication"
    script = step_script("finalize", "Recheck the live release assets")
    for fragment in (
        'gh release view "${GITHUB_REF_NAME}" --json assets',
        "release-assets-final.json",
        "release_assets_cli verify",
    ):
        assert fragment in script, f"the recheck must include {fragment!r}"
