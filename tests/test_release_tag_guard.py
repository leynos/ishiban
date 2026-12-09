"""The release guard binds every publication to the tag's current commit."""

import os
import typing as typ

import pytest

from tests.release_workflow_support import install_tool, run_bash, step_script

if typ.TYPE_CHECKING:
    import pathlib
    import subprocess

_TAG = "v1.2.3"
_SHA = "a" * 40
_MOVED = "b" * 40


def _run(
    tmp_path: pathlib.Path,
    *,
    peeled: str = "",
    direct: str = "",
) -> subprocess.CompletedProcess[str]:
    """Run the tag guard against a fake remote.

    Returns
    -------
    subprocess.CompletedProcess[str]
        The completed guard command.
    """
    body = "\n".join((
        (
            '[ "$1" = ls-remote ] && [ "$2" = origin ] || '
            '{ echo "unexpected remote: $*" >&2; exit 1; }'
        ),
        'case "$3" in',
        (
            '  "refs/tags/${GITHUB_REF_NAME}^{}") '
            '[ -z "${FAKE_PEELED}" ] || '
            "printf '%s\\trefs/tags/%s^{}\\n' \"${FAKE_PEELED}\" "
            '"${GITHUB_REF_NAME}" ;;'
        ),
        (
            '  "refs/tags/${GITHUB_REF_NAME}") '
            '[ -z "${FAKE_DIRECT}" ] || '
            "printf '%s\\trefs/tags/%s\\n' \"${FAKE_DIRECT}\" "
            '"${GITHUB_REF_NAME}" ;;'
        ),
        '  *) echo "unexpected ref: $3" >&2; exit 1 ;;',
        "esac",
    ))
    install_tool(tmp_path / "tools", "git", body)
    environment = {
        "PATH": os.pathsep.join((str(tmp_path / "tools"), os.defpath)),
        "GITHUB_REF_NAME": _TAG,
        "GITHUB_SHA": _SHA,
        "FAKE_PEELED": peeled,
        "FAKE_DIRECT": direct,
    }
    return run_bash(
        step_script("version", "Verify the tag still names this commit"),
        tmp_path,
        environment,
    )


def test_an_annotated_tag_is_peeled_to_its_commit(tmp_path: pathlib.Path) -> None:
    """An annotated tag names a tag object, so the guard compares its commit."""
    completed = _run(tmp_path, peeled=_SHA, direct=_MOVED)

    assert completed.returncode == 0, completed.stderr


def test_a_lightweight_tag_is_compared_directly(tmp_path: pathlib.Path) -> None:
    """A lightweight tag has no peeled ref, so its own ref is the commit."""
    completed = _run(tmp_path, direct=_SHA)

    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize(
    ("peeled", "direct"),
    [(_MOVED, _MOVED), ("", _MOVED)],
    ids=["annotated", "lightweight"],
)
def test_a_moved_tag_stops_publication(
    tmp_path: pathlib.Path, peeled: str, direct: str
) -> None:
    """A tag that names another commit must not publish this run's bytes."""
    completed = _run(tmp_path, peeled=peeled, direct=direct)

    assert completed.returncode != 0, "a moved tag must fail the guard"
    assert "::error title=tag-moved::" in completed.stderr, (
        "the failure must be a workflow annotation"
    )


def test_an_unknown_tag_stops_publication(tmp_path: pathlib.Path) -> None:
    """A tag the remote no longer lists must fail rather than compare empty."""
    completed = _run(tmp_path)

    assert completed.returncode != 0, "a missing tag must fail the guard"
    assert "an unknown commit" in completed.stderr, (
        "the failure must name the missing commit"
    )
