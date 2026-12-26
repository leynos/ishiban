"""Verify that ``collect`` enriches pull requests only when GitHub is enabled."""

import contextlib
import typing as typ
from unittest import mock

import msgspec
import pytest
from test_github_pr_support import write_test_github_app_config

from ishiban import cli, protocol
from ishiban import collector as observation
from ishiban.collector import Collector
from ishiban.domain import PullRequest

if typ.TYPE_CHECKING:
    from pathlib import Path

    from cmd_mox import CmdMox


class ObserverCompleteError(RuntimeError):
    """End one real collector after its initial PR reconciliation."""


class CliPullRequest(msgspec.Struct):
    """Only the retained PR fields needed by the CLI option contract."""

    url: str
    status: str
    title: str | None


class CliSession(msgspec.Struct, rename="camel"):
    """The stage and associated PRs projected by one collector run."""

    stage: str
    pull_requests: list[CliPullRequest]


class CliSnapshot(msgspec.Struct):
    """Narrow public snapshot for one CLI collector invocation."""

    sessions: list[CliSession]


def _mock_active_pr_catalogue(cmd_mox: CmdMox, pr_url: str) -> None:
    """Provide one active session whose PR can be enriched by the collector."""
    cmd_mox.mock("lody").with_args(
        "session", "list", "--workspace", "leynos", "--all", "--json"
    ).returns(
        stdout=msgspec.json.encode({
            "ok": True,
            "workspaceId": "w1",
            "sessions": [
                {
                    "id": "s1",
                    "title": "Task",
                    "pullRequests": [{"url": pr_url, "status": "open"}],
                }
            ],
        }).decode()
    )


def _observe_once(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, str, str, str | None]]:
    """Stop the collector after one reconciliation.

    Returns
    -------
    list
        Filled with the stage, PR address, status and title that it stored.
    """
    projections: list[tuple[str, str, str, str | None]] = []

    async def observe_once(
        self: Collector, catalogue: protocol.Catalogue | None = None
    ) -> None:
        """Reconcile real PR metadata, then stop the endless observer loop.

        Raises
        ------
        ObserverCompleteError
            Stops this bounded collector scenario after one reconciliation.
        """
        assert isinstance(catalogue, protocol.Catalogue), (
            "CLI must pass its decoded initial catalogue."
        )
        await self.reconcile(catalogue)
        snapshot = msgspec.convert(await self.store.snapshot(), type=CliSnapshot)
        assert len(snapshot.sessions) == 1, "The catalogue must retain its session."
        session = snapshot.sessions[0]
        assert len(session.pull_requests) == 1, (
            "Disabling enrichment must retain the catalogue PR association."
        )
        request = session.pull_requests[0]
        projections.append((session.stage, request.url, request.status, request.title))
        raise ObserverCompleteError

    monkeypatch.setattr(Collector, "_follow", observe_once)
    return projections


def _replace_roadmap_worker(monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    """Keep the worker's own Lody reads out of a slow run.

    Returns
    -------
    mock.Mock
        Records each start.
    """
    worker = mock.Mock(return_value=contextlib.nullcontext())
    monkeypatch.setattr(cli, "roadmap_worker", worker)
    return worker


@pytest.mark.parametrize(
    "case",
    [
        ((), "refine", 1),
        (("--no-github",), "unclassified", 0),
    ],
    ids=["default", "no-github"],
)
def test_collect_github_flag_controls_real_pr_enrichment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
    case: tuple[tuple[str, ...], str, int],
) -> None:
    """Cyclopts controls whether an untitled active PR can gain a stage."""
    flags, expected_stage, expected_lookups = case
    pr_url = "https://github.com/leynos/ishiban/pull/1"
    _mock_active_pr_catalogue(cmd_mox, pr_url)
    lookup = mock.AsyncMock(
        return_value=mock.Mock(
            records={
                pr_url: PullRequest(url=pr_url, status="open", title="Build task")
            },
            is_partial=False,
        )
    )
    monkeypatch.setattr(observation, "read_pull_requests", lookup)
    worker = _replace_roadmap_worker(monkeypatch)
    projections = _observe_once(monkeypatch)
    state = tmp_path / "state"
    config_dir = tmp_path / "config"
    if not flags:
        write_test_github_app_config(config_dir)
    with pytest.raises(ObserverCompleteError):
        cli.app(
            [
                "collect",
                "--state-directory",
                str(state),
                "--config-directory",
                str(config_dir),
                *flags,
            ],
            exit_on_error=False,
            print_error=False,
            result_action="return_value",
        )
    expected_title = "Build task" if expected_lookups else None
    assert projections == [(expected_stage, pr_url, "open", expected_title)], (
        "The flag controls enrichment while retaining the active PR association."
    )
    assert lookup.await_count == expected_lookups, (
        "Disabling GitHub enrichment must make no metadata lookup."
    )
    assert worker.call_count == expected_lookups, (
        "Disabling GitHub enrichment must start no roadmap worker."
    )
