"""Run published collector and server examples through their boundary."""

import contextlib
import dataclasses as dc
import json
import pathlib  # ruff: ignore[typing-only-standard-library-import] - pytest-bdd resolves step annotations at runtime.
import shlex
import typing as typ
from unittest import mock

import pytest
from documentation_examples import load_user_guide_examples
from pytest_bdd import given, scenarios, then, when
from test_github_pr_support import write_test_github_app_config

from ishiban import cli
from ishiban.collector import Collector

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from cmd_mox import CmdMox

scenarios("features/user-guide-commands.feature")


@dc.dataclass(slots=True)
class GuideRun:
    """One isolated CLI run and its intercepted listener evidence."""

    state_directory: pathlib.Path
    working_directories: tuple[pathlib.Path, pathlib.Path]
    observer: mock.AsyncMock
    listener: mock.Mock


@pytest.fixture
def published_examples() -> dict[str, str]:
    """Load the shipped guide once for this behavioural scenario.

    Returns
    -------
    dict[str, str]
        Marked command source from the published document.
    """
    return load_user_guide_examples()


@given("the published collector and server examples", target_fixture="commands")
def published_commands(
    published_examples: dict[str, str],
) -> tuple[list[str], list[str]]:
    """Read both command lines from the shipped users' guide.

    Returns
    -------
    tuple[list[str], list[str]]
        Collector and server argv from their tested-example markers.
    """
    return shlex.split(published_examples["collect"]), shlex.split(
        published_examples["serve"]
    )


@when(
    "I run their Cyclopts commands with read-only Lody fixtures",
    target_fixture="guide_run",
)
def run_documented_cli(
    commands: tuple[list[str], list[str]],
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: object,
) -> GuideRun:
    """Parse published flags while replacing only external and endless edges.

    Returns
    -------
    GuideRun
        The resulting isolated state and intercepted listener.
    """
    collect_argv, serve_argv = commands
    assert collect_argv[:3] == serve_argv[:3] == ["uv", "run", "ishiban"], (
        "Both published commands must target the installed Ishiban CLI."
    )
    command_mocks = typ.cast("CmdMox", cmd_mox)
    command_mocks.stub("lody").with_args(
        "session", "list", "--workspace", "leynos", "--all", "--json"
    ).returns(stdout='{"ok":true,"workspaceId":"w1","sessions":[]}')
    observer = mock.AsyncMock()
    monkeypatch.setattr(Collector, "run", observer)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    write_test_github_app_config(tmp_path / "home" / ".config" / "ishiban")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))
    collector_directory = tmp_path / "collector-checkout"
    collector_directory.mkdir()
    monkeypatch.chdir(collector_directory)
    cli.app(
        collect_argv[3:],
        exit_on_error=False,
        print_error=False,
        result_action="return_value",
    )

    server_directory = tmp_path / "server-checkout"
    server_directory.mkdir()
    assets = tmp_path / "web"
    assets.mkdir()
    (assets / "index.html").write_text("<title>Ishiban</title>", encoding="utf-8")

    @contextlib.contextmanager
    def resource(_web_root: pathlib.Path | None) -> cabc.Iterator[pathlib.Path]:
        """Replace only the installed-resource edge with the built fixture.

        Yields
        ------
        pathlib.Path
            The fixture asset directory the documented command would serve.
        """
        yield assets

    listener = mock.Mock()
    monkeypatch.setattr(cli.board_server, "run", listener)
    monkeypatch.setattr(cli, "selected_web_root", resource)
    monkeypatch.chdir(server_directory)
    cli.app(
        serve_argv[3:],
        exit_on_error=False,
        print_error=False,
        result_action="return_value",
    )
    return GuideRun(
        tmp_path / "xdg-state" / "ishiban",
        (collector_directory, server_directory),
        observer,
        listener,
    )


@then("the collector identity reaches a loopback-only server")
def verify_documented_cli(guide_run: GuideRun) -> None:
    """Verify the shared identity persists without binding a real port."""
    config = json.loads((guide_run.state_directory / "workspace.json").read_text())
    assert config == {"workspaceId": "w1", "selector": "leynos"}, (
        "The collector must persist the selected workspace for the server."
    )
    for directory in guide_run.working_directories:
        assert not (directory / ".ishiban").exists(), (
            "The published commands must not create working-directory state."
        )
    guide_run.observer.assert_awaited_once()
    guide_run.listener.assert_called_once()
    kwargs = guide_run.listener.call_args.kwargs
    assert kwargs["host"] == "127.0.0.1", "The server must stay on loopback."
    assert kwargs["port"] == 8765, "The documented server uses its default port."
    assert kwargs["workers"] == 1, "The local database supports one API worker."
