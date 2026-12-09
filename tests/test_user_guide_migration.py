"""Run the published migration example at its shell boundary."""

import os
import shutil
import stat
import subprocess  # ruff: ignore[suspicious-subprocess-import] - published repository examples, not external input.
import typing as typ

import pytest
from documentation_examples import load_user_guide_examples

if typ.TYPE_CHECKING:
    import pathlib

LEGACY_FILES: dict[str, tuple[bytes, int]] = {
    "workspace.json": (b'{"workspaceId":"w1","selector":"leynos"}', 0o644),
    "observatory.sqlite3": (b"journal bytes", 0o644),
    "observatory.sqlite3-wal": (b"wal bytes", 0o600),
    "observatory.sqlite3.activity.sqlite3": (b"activity bytes", 0o644),
    "interface-state.key": (b"k" * 32, 0o600),
}


@pytest.fixture
def migration_example() -> str:
    """Return the published migration example source.

    Returns
    -------
    str
        Marked Bash source from the published users' guide.
    """
    return load_user_guide_examples()["migrate-state"]


def _run_bash_example(
    source: str, working_directory: pathlib.Path, environment: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run one published Bash example in an isolated directory.

    Returns
    -------
    subprocess.CompletedProcess[str]
        The completed example with captured diagnostic text.
    """
    bash = shutil.which("bash")
    assert bash is not None, "The published example requires an installed bash."
    return subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - the repository's own published example.
        [bash, "-c", source],
        cwd=working_directory,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def _state_snapshot(directory: pathlib.Path) -> dict[str, tuple[bytes, int]]:
    """Read each legacy filename's exact bytes and permission bits.

    Returns
    -------
    dict[str, tuple[bytes, int]]
        The recorded content and mode for every expected legacy file.
    """
    return {
        name: (
            (directory / name).read_bytes(),
            stat.S_IMODE((directory / name).stat().st_mode),
        )
        for name in LEGACY_FILES
    }


def _seed_legacy_state(directory: pathlib.Path) -> None:
    """Create representative legacy files with private and shared modes."""
    directory.mkdir(parents=True)
    directory.chmod(0o700)
    for name, (content, mode) in LEGACY_FILES.items():
        path = directory / name
        path.write_bytes(content)
        path.chmod(mode)


def _isolated_environment(tmp_path: pathlib.Path) -> dict[str, str]:
    """Return a subprocess environment with private home and XDG roots.

    Returns
    -------
    dict[str, str]
        The inherited environment with isolated HOME and XDG_STATE_HOME.
    """
    environment = os.environ.copy()
    # A developer's own opt-in must not silently select the preservation path
    # in the scenarios that assert the default refusal.
    environment.pop("PRESERVE_NEW_DEFAULT", None)
    environment["HOME"] = str(tmp_path / "home")
    environment["XDG_STATE_HOME"] = str(tmp_path / "xdg-state")
    return environment


def test_documented_migration_moves_legacy_state_unchanged(
    tmp_path: pathlib.Path, migration_example: str
) -> None:
    """The published move relocates every legacy file with its exact bytes."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _seed_legacy_state(checkout / ".ishiban")

    result = _run_bash_example(
        migration_example, checkout, _isolated_environment(tmp_path)
    )

    assert result.returncode == 0, result.stderr
    destination = tmp_path / "xdg-state" / "ishiban"
    assert not (checkout / ".ishiban").exists(), "The move must remove the old path."
    assert stat.S_IMODE(destination.stat().st_mode) == 0o700, (
        "The moved directory must retain its private mode."
    )
    assert _state_snapshot(destination) == LEGACY_FILES, (
        "The move must preserve each file's exact bytes and permissions."
    )


def test_documented_migration_refuses_an_existing_destination(
    tmp_path: pathlib.Path, migration_example: str
) -> None:
    """An occupied destination stops the example before either tree changes."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _seed_legacy_state(checkout / ".ishiban")
    destination = tmp_path / "xdg-state" / "ishiban"
    destination.mkdir(parents=True)
    sentinel = destination / "workspace.json"
    sentinel.write_bytes(b"existing state")

    result = _run_bash_example(
        migration_example, checkout, _isolated_environment(tmp_path)
    )

    assert result.returncode != 0, "An occupied destination must fail the example."
    assert "Refusing to merge" in result.stderr, "The refusal must be explicit."
    assert (checkout / ".ishiban" / "workspace.json").is_file(), (
        "The legacy directory must remain in place."
    )
    assert sentinel.read_bytes() == b"existing state", (
        "The existing destination must be unchanged."
    )
    assert not (destination / "observatory.sqlite3").exists(), (
        "No legacy file may be merged into the destination."
    )


def test_documented_migration_preserves_a_fresh_default(
    tmp_path: pathlib.Path, migration_example: str
) -> None:
    """The upgrade path keeps the directory a first collect run created."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _seed_legacy_state(checkout / ".ishiban")
    destination = tmp_path / "xdg-state" / "ishiban"
    destination.mkdir(parents=True)
    fresh_marker = b'{"workspaceId":"w1","selector":"leynos"}'
    (destination / "workspace.json").write_bytes(fresh_marker)
    environment = _isolated_environment(tmp_path)
    environment["PRESERVE_NEW_DEFAULT"] = "1"

    result = _run_bash_example(migration_example, checkout, environment)

    assert result.returncode == 0, result.stderr
    preserved = tmp_path / "xdg-state" / "ishiban.before-migration"
    assert (preserved / "workspace.json").read_bytes() == fresh_marker, (
        "The fresh default must be preserved unchanged."
    )
    assert _state_snapshot(destination) == LEGACY_FILES, (
        "The legacy state must replace the fresh default."
    )


def test_documented_migration_rejects_an_existing_backup(
    tmp_path: pathlib.Path, migration_example: str
) -> None:
    """An occupied backup name stops the example before either tree changes."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _seed_legacy_state(checkout / ".ishiban")
    destination = tmp_path / "xdg-state" / "ishiban"
    destination.mkdir(parents=True)
    (destination / "workspace.json").write_bytes(b"fresh default")
    preserved = tmp_path / "xdg-state" / "ishiban.before-migration"
    preserved.mkdir()
    sentinel = preserved / "workspace.json"
    sentinel.write_bytes(b"earlier backup")
    environment = _isolated_environment(tmp_path)
    environment["PRESERVE_NEW_DEFAULT"] = "1"

    result = _run_bash_example(migration_example, checkout, environment)

    assert result.returncode != 0, "An occupied backup must fail the example."
    assert "Refusing to overwrite" in result.stderr, "The refusal must be explicit."
    assert sentinel.read_bytes() == b"earlier backup", (
        "The earlier backup must be unchanged."
    )
    assert (checkout / ".ishiban" / "workspace.json").is_file(), (
        "The legacy directory must remain in place."
    )
    assert (destination / "workspace.json").read_bytes() == b"fresh default", (
        "The fresh default must not receive the legacy files."
    )
    assert not (preserved / "ishiban").exists(), (
        "The preservation move must not nest the default inside the backup."
    )


def test_documented_migration_rejects_a_symbolic_link(
    tmp_path: pathlib.Path, migration_example: str
) -> None:
    """A linked legacy directory is refused rather than moved as a link."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    target = tmp_path / "shared-state"
    _seed_legacy_state(target)
    (checkout / ".ishiban").symlink_to(target, target_is_directory=True)

    result = _run_bash_example(
        migration_example, checkout, _isolated_environment(tmp_path)
    )

    assert result.returncode != 0, "A symbolic link must fail the example."
    assert "Refusing to move a symbolic link" in result.stderr, (
        "The refusal must be explicit."
    )
    assert (checkout / ".ishiban").is_symlink(), "The link must remain in place."
    assert (target / "workspace.json").is_file(), "The link target must be unchanged."
    assert not (tmp_path / "xdg-state" / "ishiban").exists(), (
        "Nothing may be migrated for a linked directory."
    )


def test_documented_migration_resolves_an_unset_home_like_the_cli(
    tmp_path: pathlib.Path, migration_example: str
) -> None:
    """An unset HOME falls back to the account home, as the CLI does."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _seed_legacy_state(checkout / ".ishiban")
    account_home = tmp_path / "account-home"
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    fake_python = fake_bin / "python3"
    fake_python.write_text(
        "#!/bin/sh\nprintf '%s\\n' " + str(account_home) + "\n",
        encoding="utf-8",
    )
    fake_python.chmod(0o755)
    environment = _isolated_environment(tmp_path)
    environment.pop("HOME", None)
    environment["XDG_STATE_HOME"] = "relative-state"
    environment["PATH"] = f"{fake_bin}{os.pathsep}{environment['PATH']}"

    result = _run_bash_example(migration_example, checkout, environment)

    assert result.returncode == 0, result.stderr
    destination = account_home / ".local" / "state" / "ishiban"
    assert _state_snapshot(destination) == LEGACY_FILES, (
        "The resolved account home must receive the legacy state."
    )
    assert not (checkout / ".ishiban").exists(), "The move must remove the old path."


def test_documented_migration_rejects_an_unusable_home(
    tmp_path: pathlib.Path, migration_example: str
) -> None:
    """The example refuses to move state where the CLI could not reopen it."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _seed_legacy_state(checkout / ".ishiban")
    environment = _isolated_environment(tmp_path)
    environment["XDG_STATE_HOME"] = "relative-state"
    environment["HOME"] = "relative-home"

    result = _run_bash_example(migration_example, checkout, environment)

    assert result.returncode != 0, "An unusable home must fail the example."
    assert "explicit --state-directory" in result.stderr, (
        "The example must offer the explicit override."
    )
    assert (checkout / ".ishiban" / "workspace.json").is_file(), (
        "No legacy file may move when the destination is unusable."
    )
    assert not (checkout / "relative-home").exists(), (
        "The example must not create a relative destination."
    )
