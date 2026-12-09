"""Resolve and probe the shared state directory without hidden side effects."""

import io
import pathlib

import cyclopts
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ishiban import cli, workspace_state

COMMAND_CHAIN = ("collect",)


def test_autouse_xdg_root_is_isolated_under_tmp_path(
    isolated_xdg_state_home: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    """The suite-wide XDG root lives inside this test's temporary tree."""
    assert isolated_xdg_state_home == tmp_path / "xdg-state", (
        "The autouse fixture must keep default state off the developer's machine."
    )


def _unavailable_home() -> pathlib.Path:
    """Simulate a platform whose home directory cannot be determined.

    Raises
    ------
    RuntimeError
        Always, matching ``pathlib.Path.home()`` without a usable home.
    """
    message = "No home directory."
    raise RuntimeError(message)


def _resolve(environ: dict[str, str]) -> pathlib.Path:
    """Resolve the default from an explicit environment mapping.

    Returns
    -------
    pathlib.Path
        The resolved default state directory.
    """
    return cli.default_state_directory(environ, command_chain=COMMAND_CHAIN)


def _assert_unresolvable(environ: dict[str, str]) -> None:
    """Assert the shared diagnostic without touching the filesystem."""
    with pytest.raises(cyclopts.ValidationError) as rejected:
        cli.default_state_directory(environ, command_chain=COMMAND_CHAIN)
    message = str(rejected.value)
    assert "XDG_STATE_HOME" in message, "The remedy must name the XDG variable."
    assert "--state-directory" in message, "The remedy must name the CLI override."


def test_absolute_xdg_root_selects_the_shared_directory(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A valid absolute XDG root is used without resolving or creating it."""
    resolved = _resolve({"XDG_STATE_HOME": str(tmp_path / "xdg")})

    assert resolved == tmp_path / "xdg" / "ishiban", (
        "A valid absolute XDG root must select its application directory."
    )
    assert resolved.is_absolute(), "The default must not depend on the cwd."
    assert not resolved.exists(), "Resolution must not create directories."
    captured = capsys.readouterr()
    assert not captured.out, "Resolution must write nothing to standard output."
    assert not captured.err, "Resolution must write nothing to standard error."


def test_unset_xdg_root_falls_back_to_local_state(tmp_path: pathlib.Path) -> None:
    """An absent XDG state root selects $HOME/.local/state."""
    home = tmp_path / "home"

    resolved = _resolve({"HOME": str(home)})

    assert resolved == home / ".local" / "state" / "ishiban", (
        "An absent XDG root must fall back to the home state directory."
    )
    assert not resolved.exists(), "Resolution must not create directories."


@pytest.mark.parametrize(
    "value", ["", "relative/state", "~/.state"], ids=["empty", "relative", "tilde"]
)
def test_invalid_xdg_root_is_ignored(tmp_path: pathlib.Path, value: str) -> None:
    """Empty and relative values are invalid under the XDG specification."""
    home = tmp_path / "home"

    resolved = _resolve({"XDG_STATE_HOME": value, "HOME": str(home)})

    assert resolved == home / ".local" / "state" / "ishiban", (
        "An invalid XDG root must fall back to the home state directory."
    )
    assert "~" not in str(resolved), "No tilde expansion may occur."


def test_nonexistent_xdg_root_is_returned_without_creation(
    tmp_path: pathlib.Path,
) -> None:
    """Resolution does not require the configured root to exist."""
    state_root = tmp_path / "missing" / "state"

    resolved = _resolve({"XDG_STATE_HOME": str(state_root)})

    assert resolved == state_root / "ishiban", (
        "A missing XDG root must still be selected."
    )
    assert not state_root.exists(), "Resolution must not create the XDG root."


@pytest.mark.parametrize("value", ["", "relative"], ids=["empty", "relative"])
def test_unusable_home_is_rejected(value: str) -> None:
    """An empty or relative HOME cannot anchor the fallback state directory."""
    _assert_unresolvable({"HOME": value})


def test_injected_home_provider_anchors_the_fallback(tmp_path: pathlib.Path) -> None:
    """An injected home provider supplies the fallback without process state."""
    home = tmp_path / "home"

    resolved = cli.default_state_directory(
        {}, command_chain=COMMAND_CHAIN, home=lambda: home
    )

    assert resolved == home / ".local" / "state" / "ishiban", (
        "The injected home provider must anchor the fallback directory."
    )


def test_real_home_provider_is_absolute_when_home_is_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real home provider resolves an absolute fallback without HOME."""
    monkeypatch.delenv("HOME", raising=False)

    resolved = cli.default_state_directory({}, command_chain=COMMAND_CHAIN)

    assert resolved.is_absolute(), (
        "The platform home provider must yield an absolute state directory."
    )


def test_undeterminable_home_is_rejected() -> None:
    """A platform without a home directory reports the same remedy."""
    with pytest.raises(cyclopts.ValidationError) as rejected:
        cli.default_state_directory(
            {}, command_chain=COMMAND_CHAIN, home=_unavailable_home
        )
    message = str(rejected.value)
    assert "XDG_STATE_HOME" in message, "The remedy must name the XDG variable."
    assert "--state-directory" in message, "The remedy must name the CLI override."


@given(
    value=st.text(max_size=64).filter(
        lambda candidate: (
            "\x00" not in candidate and not pathlib.Path(candidate).is_absolute()
        )
    )
)
@settings(max_examples=50)
def test_every_resolved_default_is_absolute(value: str) -> None:
    """Invalid XDG values always fall back to the absolute per-user default."""
    home = pathlib.Path("/srv/ishiban-property-home")

    resolved = cli.default_state_directory(
        {"XDG_STATE_HOME": value, "HOME": str(home)},
        command_chain=COMMAND_CHAIN,
    )

    assert resolved == home / ".local" / "state" / "ishiban", (
        "Every invalid XDG value must select the home fallback."
    )
    assert resolved.is_absolute(), "The default must never be relative."


def test_resolver_does_not_expand_environment_variables(tmp_path: pathlib.Path) -> None:
    """A configured value is used literally, as the XDG specification requires."""
    state_root = tmp_path / "$ISHIBAN_STATE"

    resolved = _resolve({
        "XDG_STATE_HOME": str(state_root),
        "ISHIBAN_STATE": str(tmp_path / "expanded"),
    })

    assert resolved == state_root / "ishiban", (
        "A configured absolute XDG root must be used literally."
    )
    assert "expanded" not in str(resolved), "Variables must not be expanded."


@pytest.mark.parametrize("explicit", ["relative/state", "/srv/state"])
def test_selection_returns_every_explicit_override_unchanged(explicit: str) -> None:
    """An explicit override is a query result, never a resolved path."""
    selected = cli.select_state_directory(
        pathlib.Path(explicit),
        environ={"XDG_STATE_HOME": "/elsewhere"},
        command_chain=COMMAND_CHAIN,
    )

    assert selected == pathlib.Path(explicit), (
        "Selection must return the caller's override unchanged."
    )


def test_selection_emits_nothing_and_touches_nothing(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Selection is a query even when it resolves the shared default."""
    state_root = tmp_path / "xdg"

    selected = cli.select_state_directory(
        None,
        environ={"XDG_STATE_HOME": str(state_root)},
        command_chain=COMMAND_CHAIN,
    )

    assert selected == state_root / "ishiban", (
        "An omitted option must select the resolved default."
    )
    assert not state_root.exists(), "Selection must create no directories."
    captured = capsys.readouterr()
    assert not captured.out, "Selection must write nothing to standard output."
    assert not captured.err, "Selection must emit no notice."


def _write_legacy_marker(directory: pathlib.Path) -> pathlib.Path:
    """Create a working-directory state marker and return its legacy directory.

    Returns
    -------
    pathlib.Path
        The legacy ``.ishiban`` directory.
    """
    legacy = directory / ".ishiban"
    legacy.mkdir(parents=True)
    (legacy / "workspace.json").write_bytes(b'{"workspaceId":"w0","selector":"legacy"}')
    return legacy


def test_probe_reports_foreign_working_directory_state(
    tmp_path: pathlib.Path,
) -> None:
    """A legacy marker for another directory is reported without reading it."""
    legacy = _write_legacy_marker(tmp_path)

    state = workspace_state.probe_legacy_state(tmp_path, tmp_path / "xdg" / "ishiban")

    assert state.directory == legacy, "The probe must return the legacy directory."
    assert state.is_readable, "A readable probe must be reported as readable."


def test_probe_ignores_absent_and_matching_state(tmp_path: pathlib.Path) -> None:
    """Absent state and the selected directory itself produce no report."""
    resolved = tmp_path / ".ishiban"
    _write_legacy_marker(tmp_path)

    matching = workspace_state.probe_legacy_state(tmp_path, resolved)
    absent = workspace_state.probe_legacy_state(tmp_path / "empty", resolved)

    assert matching.directory is None, "The selected directory is not legacy state."
    assert absent.directory is None, "An absent marker is not legacy state."


def test_probe_distinguishes_unreadable_and_non_regular_markers(
    tmp_path: pathlib.Path,
) -> None:
    """Only a readable regular file is legacy state worth reporting."""
    unreadable = tmp_path / "unreadable"
    (unreadable / ".ishiban").mkdir(parents=True)
    (unreadable / ".ishiban" / "workspace.json").symlink_to("workspace.json")
    non_regular = tmp_path / "non-regular"
    (non_regular / ".ishiban" / "workspace.json").mkdir(parents=True)

    unreadable_state = workspace_state.probe_legacy_state(
        unreadable, unreadable / "xdg" / "ishiban"
    )
    non_regular_state = workspace_state.probe_legacy_state(
        non_regular, non_regular / "xdg" / "ishiban"
    )

    assert not unreadable_state.is_readable, "An unreachable marker is unreadable."
    assert unreadable_state.directory is None, (
        "An unreadable probe reports no directory."
    )
    assert non_regular_state.is_readable, (
        "A directory named like the marker is a readable absence."
    )
    assert non_regular_state.directory is None, (
        "A non-regular marker is not legacy state."
    )


def test_notice_names_both_paths_and_the_override(tmp_path: pathlib.Path) -> None:
    """A found legacy directory produces one actionable sentence set."""
    legacy = _write_legacy_marker(tmp_path)
    resolved = tmp_path / "xdg" / "ishiban"

    notice = workspace_state.legacy_state_notice(
        workspace_state.probe_legacy_state(tmp_path, resolved), resolved
    )

    assert notice is not None, "A found legacy directory must produce a notice."
    assert str(legacy) in notice, "The legacy path must be named."
    assert str(resolved) in notice, "The resolved default must be named."
    assert "--state-directory" in notice, "The override remedy must be offered."


def test_probe_and_announce_treat_inspection_errors_as_silent(
    tmp_path: pathlib.Path,
) -> None:
    """An inspection error is unreadable and emits no advisory notice."""
    _write_legacy_marker(tmp_path)
    resolved = tmp_path / "xdg" / "ishiban"
    real_stat = pathlib.Path.stat

    def deny_marker(self: pathlib.Path, *, follow_symlinks: bool = True) -> object:
        """Make the marker's metadata unavailable for this scenario.

        Returns
        -------
        object
            The real metadata for every path except the marker.

        Raises
        ------
        PermissionError
            For the workspace marker.
        """
        if self.name == "workspace.json":
            raise PermissionError
        return real_stat(self, follow_symlinks=follow_symlinks)

    stream = io.StringIO()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pathlib.Path, "stat", deny_marker)
        state = workspace_state.probe_legacy_state(tmp_path, resolved)
        workspace_state.announce_legacy_state(resolved, cwd=tmp_path, stream=stream)

    assert not state.is_readable, "An inspection error must be unreadable."
    assert state.directory is None, "An inspection error reports no directory."
    assert not stream.getvalue(), "An unreadable probe must emit no notice."


def test_announce_writes_one_notice_to_the_supplied_stream(
    tmp_path: pathlib.Path,
) -> None:
    """The caller's stream receives the notice; no process stream is touched."""
    _write_legacy_marker(tmp_path)
    resolved = tmp_path / "xdg" / "ishiban"
    stream = io.StringIO()

    workspace_state.announce_legacy_state(resolved, cwd=tmp_path, stream=stream)

    assert "Legacy state found" in stream.getvalue(), (
        "A found legacy directory must produce one notice."
    )


def test_announce_is_silent_for_unavailable_or_absent_probes(
    tmp_path: pathlib.Path,
) -> None:
    """An unavailable working directory or absent marker emits nothing."""
    resolved = tmp_path / "xdg" / "ishiban"
    stream = io.StringIO()

    workspace_state.announce_legacy_state(resolved, cwd=None, stream=stream)
    workspace_state.announce_legacy_state(
        resolved, cwd=tmp_path / "empty", stream=stream
    )
    workspace_state.announce_legacy_state(
        resolved,
        cwd=tmp_path,
        stream=stream,
    )

    assert not stream.getvalue(), "An advisory notice must never be invented."
    assert (
        workspace_state.legacy_state_notice(
            workspace_state.LegacyState(is_readable=False), resolved
        )
        is None
    ), "An unreadable probe must not present a confirmed absence as a notice."
