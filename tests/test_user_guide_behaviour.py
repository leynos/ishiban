"""Run published collector, server and export examples through the CLI boundary."""

import dataclasses as dc
import json
import pathlib
import shlex
import typing as typ
from unittest import mock

import pytest
from documentation_examples import load_user_guide_examples
from pytest_bdd import given, parsers, scenarios, then, when

from ishiban import cli
from ishiban.collector import Collector

if typ.TYPE_CHECKING:
    from cmd_mox import CmdMox

scenarios("features/user-guide-commands.feature")


@dc.dataclass(slots=True)
class GuideRun:
    """One isolated CLI run and its intercepted listener evidence."""

    state_directory: pathlib.Path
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


# Scenario wording for each command that reads the collector's saved state.
_COMPANION_EXAMPLES = {"server": "serve", "export": "export"}


@given(
    parsers.re(r"the published collector and (?P<companion>server|export) examples"),
    target_fixture="commands",
)
def published_commands(
    published_examples: dict[str, str], companion: str
) -> tuple[list[str], list[str]]:
    """Read the collector line and its companion from the shipped users' guide.

    Returns
    -------
    tuple[list[str], list[str]]
        Collector argv, then the companion command's argv.
    """
    return shlex.split(published_examples["collect"]), shlex.split(
        published_examples[_COMPANION_EXAMPLES[companion]]
    )


def _dispatch(argv: list[str]) -> None:
    """Run one published ``uv run ishiban`` line through Cyclopts in-process."""
    cli.app(
        argv[3:],
        exit_on_error=False,
        print_error=False,
        result_action="return_value",
    )


def _run_collector(
    commands: tuple[list[str], list[str]],
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: object,
) -> mock.AsyncMock:
    """Run the published collector in ``tmp_path`` with its observer replaced.

    Returns
    -------
    mock.AsyncMock
        The intercepted endless observation loop.
    """
    assert all(argv[:3] == ["uv", "run", "ishiban"] for argv in commands), (
        "Both published commands must target the installed Ishiban CLI."
    )
    command_mocks = typ.cast("CmdMox", cmd_mox)
    command_mocks.mock("lody").with_args(
        "session", "list", "--workspace", "leynos", "--all", "--json"
    ).returns(stdout='{"ok":true,"workspaceId":"w1","sessions":[]}')
    observer = mock.AsyncMock()
    monkeypatch.setattr(Collector, "run", observer)
    monkeypatch.chdir(tmp_path)
    _dispatch(commands[0])
    return observer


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
    serve_argv = commands[1]
    observer = _run_collector(commands, tmp_path, monkeypatch, cmd_mox)

    assets = tmp_path / "dist"
    assets.mkdir()
    (assets / "index.html").write_text("<title>Ishiban</title>", encoding="utf-8")
    listener = mock.Mock()
    monkeypatch.setattr(cli.uvicorn, "run", listener)
    _dispatch(serve_argv)
    return GuideRun(pathlib.Path.cwd() / ".ishiban", observer, listener)


@then("the collector identity reaches a loopback-only server")
def verify_documented_cli(guide_run: GuideRun) -> None:
    """Verify workspace identity persists without binding a real port."""
    config = json.loads((guide_run.state_directory / "workspace.json").read_text())
    assert config == {"workspaceId": "w1", "selector": "leynos"}, (
        "The collector must persist the selected workspace for the server."
    )
    guide_run.observer.assert_awaited_once()
    guide_run.listener.assert_called_once()
    kwargs = guide_run.listener.call_args.kwargs
    assert kwargs["host"] == "127.0.0.1", "The server must stay on loopback."
    assert kwargs["port"] == 8765, "The documented server uses its default port."
    assert kwargs["workers"] == 1, "The local database supports one API worker."


@when(
    "I run the export after the collector has saved its identity",
    target_fixture="export_directory",
)
def run_documented_export(
    commands: tuple[list[str], list[str]],
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: object,
) -> pathlib.Path:
    """Export from the state a collector leaves before any observation.

    Returns
    -------
    pathlib.Path
        The default export directory beneath the isolated state directory.
    """
    _run_collector(commands, tmp_path, monkeypatch, cmd_mox)
    _dispatch(commands[1])
    return pathlib.Path.cwd() / ".ishiban" / "export"


@then("the status feed reports that no collector evidence is available")
def verify_documented_export(export_directory: pathlib.Path) -> None:
    """Verify the published flags write both files without claiming freshness."""
    assert sorted(path.name for path in export_directory.iterdir()) == [
        "index.html",
        "latest.json",
    ], "The documented --html flag must write the page beside the feed."
    feed = json.loads((export_directory / "latest.json").read_text(encoding="utf-8"))
    assert feed["workspaceSlug"] == "leynos", "The collector's selector is exported."
    assert feed["sessions"] == [], "An unobserved workspace exports no sessions."
    assert feed["evidence"]["status"] == "unavailable", (
        "A journal without writes must not be reported as current."
    )
    assert "Evidence: unavailable." in (export_directory / "index.html").read_text(
        encoding="utf-8"
    ), "The page states the same evidence status as the feed."
