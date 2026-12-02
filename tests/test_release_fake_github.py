"""The fake GitHub release keeps asset identity faithful to the real API."""

import json
import typing as typ

from tests.release_fake_release import fake_release
from tests.release_workflow_support import run_bash

if typ.TYPE_CHECKING:
    import pathlib
    import subprocess

_TAG = "v1.2.3"
_ASSET = "ishiban-1.2.3-py3-none-any.whl"


def _listing(root: pathlib.Path, env: dict[str, str]) -> list[dict[str, object]]:
    """Return the fake release's current asset records.

    Returns
    -------
    list[dict[str, object]]
        The decoded ``gh release view --json assets`` records.
    """
    completed = run_bash(f"gh release view {_TAG} --json assets", root, env)
    assert completed.returncode == 0, completed.stderr
    document = typ.cast(
        "dict[str, list[dict[str, object]]]", json.loads(completed.stdout)
    )
    return document["assets"]


def _delete(
    root: pathlib.Path, env: dict[str, str], record: dict[str, object]
) -> subprocess.CompletedProcess[str]:
    """Ask the fake API to delete one asset by its REST URL.

    Returns
    -------
    subprocess.CompletedProcess[str]
        The completed deletion command.
    """
    return run_bash(f'gh api --method DELETE "{record["apiUrl"]}"', root, env)


def _asset_id(record: dict[str, object]) -> str:
    """Return the numeric REST ID carried by one asset record.

    Returns
    -------
    str
        The final path segment of ``apiUrl``.
    """
    return str(record["apiUrl"]).rsplit("/", 1)[1]


def test_deleting_an_asset_invalidates_its_id_before_a_replacement(
    tmp_path: pathlib.Path,
) -> None:
    """A stale ID must not delete a replacement that reuses the filename."""
    fake = fake_release(tmp_path)
    env = fake.env()
    (fake.github / _ASSET).write_bytes(b"first")
    [original] = _listing(tmp_path, env)

    deleted = _delete(tmp_path, env, original)
    assert deleted.returncode == 0, deleted.stderr

    replacement = tmp_path / "staged" / _ASSET
    replacement.parent.mkdir()
    replacement.write_bytes(b"second")
    uploaded = run_bash(f'gh release upload {_TAG} "{replacement}"', tmp_path, env)
    assert uploaded.returncode == 0, uploaded.stderr

    [current] = _listing(tmp_path, env)
    assert _asset_id(current) != _asset_id(original), (
        "a replacement asset must receive a fresh ID"
    )

    stale = _delete(tmp_path, env, original)
    assert stale.returncode != 0, "the obsolete ID must be refused"
    assert (fake.github / _ASSET).read_bytes() == b"second", (
        "the stale deletion must leave the replacement intact"
    )
