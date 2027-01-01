"""CLI commands resolve one shared XDG state directory from any working directory."""

import pathlib
import stat
import typing as typ
from unittest import mock

import pytest
from cli_state_support import (
    COLLECT_ARGV,
    default_state_directory,
    read_marker,
    run_cli,
    serve_assets,
    stub_catalogue,
    stub_collector,
)
from falcon import testing
from hypothesis import example, given, settings
from hypothesis import strategies as st

from ishiban import cli
from ishiban.collector_wiring import collector_lock
from ishiban.storage import Store

if typ.TYPE_CHECKING:
    from cmd_mox import CmdMox

URL_PROPERTY_BASE = pathlib.Path("/srv/ishiban-url-property")


def test_default_state_is_shared_across_working_directories(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
) -> None:
    """Collector and server launched elsewhere use the same XDG state."""
    stub_catalogue(cmd_mox)
    observer = stub_collector(monkeypatch)
    first = tmp_path / "first"
    second = tmp_path / "second"
    server = tmp_path / "server"
    for directory in (first, second, server):
        directory.mkdir()
    serve_assets(server)

    monkeypatch.chdir(first)
    run_cli(COLLECT_ARGV)
    monkeypatch.chdir(second)
    run_cli(COLLECT_ARGV)

    listener = mock.Mock()
    monkeypatch.setattr(cli.board_server, "run", listener)
    monkeypatch.chdir(server)
    run_cli(["serve", "--web-root", str(server / "dist")])

    state = default_state_directory(tmp_path)
    assert read_marker(state) == {"workspaceId": "w1", "selector": "leynos"}, (
        "The shared default must retain the collector's workspace identity."
    )
    assert (state / "observatory.sqlite3").is_file(), (
        "The journal must live in the shared default."
    )
    assert (state / "collector.lock").is_file(), (
        "The collector lock must stay beside the journal."
    )
    for directory in (first, second, server):
        assert not (directory / ".ishiban").exists(), (
            "No command may create working-directory state implicitly."
        )
    assert observer.await_count == 2, (
        "The collector must complete once from each working directory."
    )
    listener.assert_called_once()


def test_relative_override_stays_relative_to_the_caller(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
) -> None:
    """An explicit relative override keeps its existing working-directory meaning."""
    stub_catalogue(cmd_mox)
    stub_collector(monkeypatch)
    working = tmp_path / "working"
    working.mkdir()
    monkeypatch.chdir(working)

    run_cli([*COLLECT_ARGV, "--state-directory", "local-state"])

    assert (working / "local-state" / "workspace.json").is_file(), (
        "A relative override must resolve against the caller's directory."
    )
    assert not default_state_directory(tmp_path).exists(), (
        "An explicit override must not also populate the default."
    )


def test_absolute_override_is_authoritative(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
) -> None:
    """An explicit absolute override replaces the shared default entirely."""
    stub_catalogue(cmd_mox)
    stub_collector(monkeypatch)
    state = tmp_path / "explicit-state"
    monkeypatch.chdir(tmp_path)

    run_cli([*COLLECT_ARGV, "--state-directory", str(state)])

    assert (state / "workspace.json").is_file(), (
        "The override must hold the workspace marker."
    )
    assert (state / "observatory.sqlite3").is_file(), (
        "The override must hold the journal."
    )
    assert not default_state_directory(tmp_path).exists(), (
        "The default must remain untouched when an override is supplied."
    )


@pytest.mark.asyncio
async def test_direct_collect_call_uses_the_shared_default(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
) -> None:
    """A direct command call resolves the same default as the parsed CLI."""
    stub_catalogue(cmd_mox)
    observer = stub_collector(monkeypatch)
    monkeypatch.chdir(tmp_path)

    await cli.collect(github=False)

    assert (default_state_directory(tmp_path) / "workspace.json").is_file(), (
        "A direct call must publish the marker in the shared default."
    )
    observer.assert_awaited_once()


@pytest.mark.asyncio
async def test_database_url_opens_a_path_with_a_query_separator(
    tmp_path: pathlib.Path,
) -> None:
    """A state path containing ``?`` must still create its journal and sidecar."""
    state = tmp_path / "state?query"
    state.mkdir()
    store = Store(cli.database_url(state), "w1")

    try:
        await store.initialize()
        await store.activity_snapshot()
    finally:
        await store.close()

    assert (state / "observatory.sqlite3").is_file(), (
        "The journal must be created in the selected directory."
    )
    assert (state / "observatory.sqlite3.activity.sqlite3").is_file(), (
        "The sidecar must be created beside the journal."
    )
    assert not (tmp_path / "state").exists(), (
        "The query separator must not truncate the database path."
    )


def test_default_collect_respects_an_owned_lock_before_reading_the_catalogue(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
) -> None:
    """The shared default keeps the collector-lock exclusion before any read."""
    catalogue = stub_catalogue(cmd_mox)
    observer = stub_collector(monkeypatch)
    monkeypatch.chdir(tmp_path)
    state = default_state_directory(tmp_path)
    state.mkdir(parents=True)

    with collector_lock(state), pytest.raises(BlockingIOError):
        run_cli(COLLECT_ARGV)

    assert catalogue.invocations == [], (
        "A blocked collector must fail before reading the catalogue."
    )
    observer.assert_not_awaited()
    assert not (state / "workspace.json").exists(), (
        "A blocked collector must not publish a workspace identity."
    )
    assert not (state / "observatory.sqlite3").exists(), (
        "A blocked collector must not initialize the journal."
    )


@example("state?query")
@example("state#fragment")
@example("state%20name")
@example("state&query=value")
@given(
    name=st.text(
        alphabet=st.characters(
            blacklist_categories=("Cs",), blacklist_characters="/\x00"
        ),
        min_size=1,
        max_size=32,
    ).filter(lambda candidate: candidate not in {".", ".."})
)
@settings(max_examples=50)
def test_database_url_keeps_url_significant_names(name: str) -> None:
    """Every directory name decodes to the selected journal path.

    The runtime passes the URL object to the storage boundary and never
    renders it, so this property pins the decoded path only; rendered-string
    escaping differs between the supported SQLAlchemy 2.0 and 2.1 lines.
    """
    directory = URL_PROPERTY_BASE / name
    expected = directory.resolve() / "observatory.sqlite3"

    url = cli.database_url(directory)

    assert url.database == str(expected), (
        "The URL object must carry the decoded journal path."
    )


def test_root_help_lists_both_commands(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The application help keeps exposing the two supported commands."""
    run_cli(["--help"])

    output = capsys.readouterr().out
    assert "collect" in output, "The collector must remain discoverable."
    assert "serve" in output, "The server must remain discoverable."
    assert not default_state_directory(tmp_path).exists(), (
        "Rendering help must not create the default state directory."
    )


@pytest.mark.parametrize("command", ["collect", "serve"])
def test_command_help_documents_the_stated_default(
    command: str, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Help states the XDG default instead of rendering the omission marker."""
    run_cli([command, "--help"])

    output = capsys.readouterr().out
    assert "XDG_STATE_HOME/ishiban" in output, (
        "The stated default must name the XDG state directory."
    )
    assert "~/.local/state/ishiban" in output, (
        "The stated default must name the home fallback."
    )
    assert "None" not in output, "The omitted default must not render as None."
    assert not default_state_directory(tmp_path).exists(), (
        "Rendering help must not create the default state directory."
    )


@pytest.mark.asyncio
async def test_serve_keeps_the_sidecar_and_signing_key_in_the_default(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
) -> None:
    """Derived state and the preference key follow the resolved directory."""
    stub_catalogue(cmd_mox)
    stub_collector(monkeypatch)
    server = tmp_path / "server"
    server.mkdir()
    serve_assets(server)
    monkeypatch.chdir(server)
    await cli.collect(github=False)
    listener = mock.Mock()
    monkeypatch.setattr(cli.board_server, "run", listener)

    run_cli(["serve", "--web-root", str(server / "dist")])

    state = default_state_directory(tmp_path)
    listener_options = listener.call_args.kwargs
    assert listener_options["host"] == "127.0.0.1", "The server must stay on loopback."
    assert listener_options["port"] == 8765, "The server uses its default port."
    assert listener_options["workers"] == 1, (
        "The local database supports one API worker."
    )
    application = listener.call_args.args[0]
    async with testing.ASGIConductor(application) as conductor:
        response = await conductor.simulate_get("/api/v1/snapshot")
    assert response.status_code == 200, "The shared default must serve reads."
    assert (state / "observatory.sqlite3.activity.sqlite3").is_file(), (
        "The activity sidecar must stay beside the journal."
    )
    key = state / "interface-state.key"
    first_key = key.read_bytes()
    assert stat.S_IMODE(key.stat().st_mode) == 0o600, (
        "The signing key must keep its private permissions."
    )

    run_cli(["serve", "--web-root", str(server / "dist")])

    assert key.read_bytes() == first_key, "Restarts must reuse the signing key."
    assert stat.S_IMODE(key.stat().st_mode) == 0o600, (
        "Reusing the key must not widen its permissions."
    )


@pytest.mark.parametrize("command", ["collect", "serve"])
def test_unavailable_working_directory_reports_skipped_legacy_probe(
    command: str,
    capsys: pytest.CaptureFixture[str],
    isolated_xdg_state_home: pathlib.Path,
) -> None:
    """A missing working directory prevents the advisory check alone."""
    expected = isolated_xdg_state_home / "ishiban"
    with mock.patch.object(pathlib.Path, "cwd", side_effect=OSError("private details")):
        selected = cli._command_directory(None, command)
    assert selected == expected, "Keep the resolved default."
    captured = capsys.readouterr()
    assert captured.err == (
        "Cannot read the working directory. Skipping the legacy state check.\n"
    ), "Report the failed check once without exception details."
    assert not captured.out, "Keep advisory diagnostics on stderr."


def test_explicit_directory_never_needs_a_legacy_probe(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Explicit selection remains usable even after a working directory is removed."""
    with mock.patch.object(pathlib.Path, "cwd", side_effect=OSError) as cwd:
        selected = cli._command_directory(tmp_path, "serve")
    cwd.assert_not_called()
    assert selected == tmp_path, "Keep the explicit directory."
    assert not capsys.readouterr().err, "The legacy check was never requested."
