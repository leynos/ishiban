"""The collector protects the saved workspace identity and reports legacy state."""

import pathlib
import typing as typ

import cyclopts
import msgspec
import pytest
from cli_state_support import (
    COLLECT_ARGV,
    default_state_directory,
    read_marker,
    run_cli,
    stub_catalogue,
    stub_collector,
)

from ishiban import cli, workspace_state
from ishiban.storage import Store

if typ.TYPE_CHECKING:
    from unittest import mock

    from cmd_mox import CmdMox


def _write_marker(directory: pathlib.Path, raw: bytes) -> bytes:
    """Write one workspace marker and return its exact bytes.

    Returns
    -------
    bytes
        The sentinel content written to the marker file.
    """
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "workspace.json").write_bytes(raw)
    return raw


def _assert_rejection_preserved(
    state: pathlib.Path, sentinel: bytes, observer: mock.AsyncMock
) -> None:
    """Check that a refused collector changed neither the marker nor the journal."""
    assert (state / "workspace.json").read_bytes() == sentinel, (
        "Rejected state must retain its exact marker bytes."
    )
    assert not (state / "observatory.sqlite3").exists(), (
        "Rejected state must not initialize a journal."
    )
    observer.assert_not_awaited()


def test_serve_reports_an_undecodable_marker(tmp_path: pathlib.Path) -> None:
    """The server refuses a corrupt marker and leaves its bytes untouched."""
    state = tmp_path / "state"
    state.mkdir()
    sentinel = b"not a workspace identity"
    (state / "workspace.json").write_bytes(sentinel)

    with pytest.raises(
        cyclopts.ValidationError, match="Cannot read the saved workspace identity"
    ) as rejected:
        run_cli(["serve", "--state-directory", str(state)])

    message = str(rejected.value)
    assert str(state.resolve()) in message, "The resolved directory must be named."
    assert (state / "workspace.json").read_bytes() == sentinel, (
        "The server must not replace a corrupt marker."
    )


def test_serve_names_the_resolved_directory_when_the_marker_is_missing(
    tmp_path: pathlib.Path,
) -> None:
    """The missing-marker diagnostic names the directory and the remedy."""
    state = tmp_path / "state"

    with pytest.raises(cyclopts.ValidationError) as rejected:
        run_cli(["serve", "--state-directory", str(state)])

    message = str(rejected.value)
    assert f"No saved workspace identity in {state.resolve()}" in message, (
        "The diagnostic must name the resolved directory."
    )
    assert "Start 'ishiban collect" in message, "The remedy must be retained."


@pytest.mark.parametrize("use_default", [True, False], ids=["default", "explicit"])
def test_collect_refuses_a_foreign_workspace_identity(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
    *,
    use_default: bool,
) -> None:
    """A marker for another workspace is never replaced or journalled over."""
    stub_catalogue(cmd_mox, workspace_id="w1")
    observer = stub_collector(monkeypatch)
    state = default_state_directory(tmp_path) if use_default else tmp_path / "state"
    sentinel = _write_marker(
        state, msgspec.json.encode({"workspaceId": "w2", "selector": "other"})
    )
    monkeypatch.chdir(tmp_path)
    argv = list(COLLECT_ARGV)
    if not use_default:
        argv.extend(["--state-directory", str(state)])

    with pytest.raises(cyclopts.ValidationError) as rejected:
        run_cli(argv)

    message = str(rejected.value)
    assert message.endswith(
        "belongs to workspace 'other' (w2); it will not be replaced by "
        "'leynos' (w1). Pass a separate --state-directory for each workspace."
    ), "The diagnostic must name both selectors and the separate-directory remedy."
    _assert_rejection_preserved(state, sentinel, observer)


def test_collect_refuses_an_undecodable_workspace_identity(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
) -> None:
    """A corrupt marker is reported rather than silently overwritten."""
    stub_catalogue(cmd_mox)
    observer = stub_collector(monkeypatch)
    state = tmp_path / "state"
    sentinel = _write_marker(state, b"not a workspace identity")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(
        cyclopts.ValidationError, match="Cannot read the saved workspace identity"
    ):
        run_cli([*COLLECT_ARGV, "--state-directory", str(state)])

    _assert_rejection_preserved(state, sentinel, observer)


@pytest.mark.asyncio
async def test_collect_republishes_the_requested_selector_for_the_same_identity(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
) -> None:
    """A matching workspace keeps its journal but accepts the new selector."""
    stub_catalogue(cmd_mox, workspace="second", workspace_id="w1")
    stub_collector(monkeypatch)
    state = tmp_path / "state"
    _write_marker(state, msgspec.json.encode({"workspaceId": "w1", "selector": "old"}))
    seeded = Store(cli.database_url(state), "w1")
    await seeded.initialize()
    generation = await seeded.begin_generation()
    await seeded.health("following", generation)
    await seeded.close()
    monkeypatch.chdir(tmp_path)

    await cli.collect(workspace="second", state_directory=state, github=False)

    assert read_marker(state) == {"workspaceId": "w1", "selector": "second"}, (
        "The requested selector must replace the saved one for the same workspace."
    )
    reopened = Store(cli.database_url(state), "w1")
    try:
        await reopened.initialize()
        events = await reopened.events(after=0)
    finally:
        await reopened.close()
    assert [event["eventType"] for event in events] == [
        "generation.started",
        "health.changed",
    ], "A matching identity must retain every committed journal row."


def test_default_serve_reports_legacy_state_without_changing_it(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated_xdg_state_home: pathlib.Path,
) -> None:
    """The server reports legacy state before its missing-marker error."""
    legacy = tmp_path / ".ishiban"
    marker_bytes = _write_marker(
        legacy, msgspec.json.encode({"workspaceId": "w0", "selector": "legacy"})
    )
    monkeypatch.chdir(tmp_path)

    with pytest.raises(cyclopts.ValidationError, match="No saved workspace identity"):
        run_cli(["serve"])

    message = capsys.readouterr().err
    assert "Legacy state found" in message, "The server must report legacy state."
    assert str(legacy) in message, "The legacy path must be named."
    assert "--state-directory" in message, "The override remedy must be offered."
    assert (legacy / "workspace.json").read_bytes() == marker_bytes, (
        "The server must not change the legacy marker."
    )
    assert not (isolated_xdg_state_home / "ishiban").exists(), (
        "The server must not create the default state directory."
    )


def test_explicit_serve_override_does_not_report_legacy_state(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A serve override is not warned about the working-directory directory."""
    _write_marker(tmp_path / ".ishiban", b'{"workspaceId":"w0","selector":"legacy"}')
    monkeypatch.chdir(tmp_path)

    with pytest.raises(cyclopts.ValidationError, match="No saved workspace identity"):
        run_cli(["serve", "--state-directory", str(tmp_path / "explicit")])

    assert "Legacy state found" not in capsys.readouterr().err, (
        "An explicit serve override must not report working-directory state."
    )


def test_default_collect_reports_legacy_state_without_changing_it(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Legacy working-directory state produces one read-only stderr notice."""
    stub_catalogue(cmd_mox)
    stub_collector(monkeypatch)
    legacy = tmp_path / ".ishiban"
    marker_bytes = _write_marker(
        legacy, msgspec.json.encode({"workspaceId": "w0", "selector": "legacy"})
    )
    (legacy / "observatory.sqlite3").write_bytes(b"legacy journal")
    monkeypatch.chdir(tmp_path)

    run_cli(COLLECT_ARGV)

    message = capsys.readouterr().err
    assert "Legacy state found" in message, "The notice must be explicit."
    assert str(legacy) in message, "The legacy path must be named."
    assert str(default_state_directory(tmp_path)) in message, (
        "The resolved default must be named."
    )
    assert "--state-directory" in message, "The override remedy must be offered."
    assert (legacy / "workspace.json").read_bytes() == marker_bytes, (
        "The legacy marker must be untouched."
    )
    assert (legacy / "observatory.sqlite3").read_bytes() == b"legacy journal", (
        "The legacy journal must be untouched."
    )
    assert (default_state_directory(tmp_path) / "workspace.json").is_file(), (
        "The collector must still use the resolved default."
    )


def test_explicit_override_does_not_report_legacy_state(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A caller who chose a directory is not warned about another one."""
    stub_catalogue(cmd_mox)
    stub_collector(monkeypatch)
    _write_marker(tmp_path / ".ishiban", b'{"workspaceId":"w0","selector":"legacy"}')
    monkeypatch.chdir(tmp_path)

    run_cli([*COLLECT_ARGV, "--state-directory", str(tmp_path / "explicit")])

    assert "Legacy state found" not in capsys.readouterr().err, (
        "An explicit override must not report working-directory state."
    )


@pytest.mark.parametrize(
    ("selector", "explicit", "has_peers", "expected"),
    [
        ("same", "verified", True, "verified"),
        ("other", "verified", False, "verified"),
        ("same", None, False, None),
        ("same", None, True, "saved"),
        ("other", None, True, None),
    ],
)
def test_saved_identity_selection(
    selector: str, explicit: str | None, *, has_peers: bool, expected: str | None
) -> None:
    """Only a matching multi-source restart may reuse an unverified marker."""
    saved = workspace_state.WorkspaceConfig("saved", "same")
    actual = workspace_state.saved_collector_identity(
        saved, selector, explicit, has_peers=has_peers
    )
    assert actual == expected, "Prefer verified IDs, then eligible saved identities."


@pytest.mark.parametrize(
    ("explicit", "has_peers", "expected"),
    [
        (None, False, False),
        (None, True, True),
        ("w1", False, False),
        ("w1", True, False),
    ],
)
def test_early_marker_lookup(
    explicit: str | None, *, has_peers: bool, expected: bool
) -> None:
    """Only a peer restart without a verified ID needs an early marker read."""
    decision = workspace_state.needs_saved_identity(explicit, has_peers=has_peers)
    assert decision is expected, "Avoid reading the marker twice on ordinary startup."


def test_missing_identity_requires_discovery() -> None:
    """A peer cannot supply the workspace identity on the first run."""
    identity = workspace_state.saved_collector_identity(
        None, "same", None, has_peers=True
    )
    assert identity is None, "First use still requires primary discovery."


@pytest.mark.parametrize(
    ("saved_id", "has_conflict"),
    [(None, False), ("w1", False), ("w2", True)],
)
def test_marker_conflicts_depend_on_identity(
    saved_id: str | None, *, has_conflict: bool
) -> None:
    """Changing the selector alone must never invalidate a workspace."""
    saved = workspace_state.WorkspaceConfig(saved_id, "old") if saved_id else None
    requested = workspace_state.WorkspaceConfig("w1", "new")
    conflict = workspace_state.workspace_conflict(
        pathlib.Path("state"), saved, requested
    )
    assert (conflict is not None) is has_conflict, "Reject only a different ID."


def test_non_file_marker_is_not_first_use(tmp_path: pathlib.Path) -> None:
    """An unusable marker must stop startup before journal initialization."""
    marker = tmp_path / "workspace.json"
    marker.mkdir()
    with pytest.raises(
        cyclopts.ValidationError, match="Cannot read the saved workspace"
    ):
        run_cli(["serve", "--state-directory", str(tmp_path)])
    assert marker.is_dir(), "Never replace an unreadable marker."


@pytest.mark.parametrize("argv", [COLLECT_ARGV, ["serve"]], ids=["collect", "serve"])
def test_dangling_marker_is_not_first_use(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
    argv: list[str],
) -> None:
    """Both commands must distinguish a dangling link from an absent marker."""
    stub_catalogue(cmd_mox)
    observer = stub_collector(monkeypatch)
    marker = tmp_path / "workspace.json"
    marker.symlink_to("missing.json")
    original = marker.lstat()

    with pytest.raises(
        cyclopts.ValidationError, match="Cannot read the saved workspace"
    ) as rejected:
        run_cli([*argv, "--state-directory", str(tmp_path)])

    assert isinstance(rejected.value.__cause__, workspace_state.WorkspaceMarkerError), (
        "Translate the marker fault at the CLI boundary."
    )
    assert marker.lstat().st_ino == original.st_ino, "Preserve the original link."
    assert marker.readlink() == pathlib.Path("missing.json"), "Keep the same target."
    assert not marker.exists(), "Leave the target absent."
    assert not (tmp_path / "observatory.sqlite3").exists(), "Do not start a journal."
    observer.assert_not_awaited()


def test_valid_marker_symlink_is_not_a_replaceable_file(tmp_path: pathlib.Path) -> None:
    """Atomic publication would replace the link rather than update its target."""
    target = tmp_path / "other.json"
    raw = b'{"workspaceId":"w1","selector":"leynos"}'
    target.write_bytes(raw)
    marker = tmp_path / "workspace.json"
    marker.symlink_to(target)
    with pytest.raises(workspace_state.WorkspaceMarkerError):
        workspace_state.read_workspace_config(tmp_path)
    assert marker.readlink() == target, "Retain the link."
    assert target.read_bytes() == raw, "Preserve the target's identity."
