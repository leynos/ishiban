"""CLI bootstrap preserves workspace identity and closes bounded local resources."""

import contextlib
import errno
import typing as typ
from unittest import mock

import cyclopts
import msgspec
import pytest
from falcon import testing
from test_github_pr_support import write_test_github_app_config

from ishiban import cli, collector_roadmaps, lody_source, protocol
from ishiban import collector as observation
from ishiban.collector import Collector
from ishiban.collector_wiring import collector_lock
from ishiban.domain import PullRequest
from ishiban.storage import Store
from ishiban.web_resources import WebResourceError

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from cmd_mox import CmdMox
    from syrupy.assertion import SnapshotAssertion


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


@pytest.mark.asyncio
@pytest.mark.parametrize("source_error", [None, RuntimeError("source failed")])
async def test_collect_persists_identity_and_releases_ownership(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
    source_error: RuntimeError | None,
) -> None:
    """Both normal completion and source failure leave reusable collector state."""
    cmd_mox.mock("lody").with_args(
        "session", "list", "--workspace", "leynos", "--all", "--json"
    ).returns(stdout='{"ok":true,"workspaceId":"w1","sessions":[]}')
    run = mock.AsyncMock(side_effect=source_error)
    monkeypatch.setattr(Collector, "run", run)
    state = tmp_path / "state"
    if source_error is None:
        await cli.collect(
            directories=cli.CommandDirectories(state_directory=state), github=False
        )
    else:
        with pytest.raises(RuntimeError, match="source failed"):
            await cli.collect(
                directories=cli.CommandDirectories(state_directory=state), github=False
            )
    marker = msgspec.json.decode((state / "workspace.json").read_bytes())
    assert marker == {"workspaceId": "w1", "selector": "leynos"}, (
        "Server bootstrap must retain the authenticated workspace identity."
    )
    assert not (state / "workspace.tmp").exists(), "The identity rename must be atomic."
    assert (state / "observatory.sqlite3").is_file(), "The journal must be initialized."
    run.assert_awaited_once()
    with collector_lock(state):
        assert marker["workspaceId"] == "w1", "Collector ownership must be released."


@pytest.mark.asyncio
async def test_collect_rejects_competing_owner_before_observation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cmd_mox: CmdMox,
) -> None:
    """A held state-directory lock blocks CLI reads and journal creation."""
    cmd_mox.mock("lody").with_args(
        "session", "list", "--workspace", "leynos", "--all", "--json"
    ).returns(stdout='{"ok":true,"workspaceId":"w1","sessions":[]}')
    catalogue_reader = mock.AsyncMock(wraps=lody_source.read_catalogue)
    monkeypatch.setattr(lody_source, "read_catalogue", catalogue_reader)
    run = mock.AsyncMock()
    monkeypatch.setattr(Collector, "run", run)
    state = tmp_path / "state"

    with collector_lock(state):
        with pytest.raises(BlockingIOError) as rejected:
            await cli.collect(
                directories=cli.CommandDirectories(state_directory=state), github=False
            )
        assert rejected.value.errno == errno.EWOULDBLOCK, (
            "A competing CLI collector must fail on the held ownership lock."
        )
        catalogue_reader.assert_not_awaited()
        run.assert_not_awaited()
        assert not (state / "workspace.json").exists(), (
            "The rejected collector must not publish a workspace identity."
        )
        assert not (state / "observatory.sqlite3").exists(), (
            "The rejected collector must not initialize or write the journal."
        )

    await cli.collect(
        directories=cli.CommandDirectories(state_directory=state), github=False
    )
    catalogue_reader.assert_awaited_once_with("leynos", "lody")
    run.assert_awaited_once()
    assert (state / "observatory.sqlite3").is_file(), (
        "A later collector must acquire ownership and initialize the journal."
    )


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
    # The roadmap worker runs beside the observer and would list repositories.
    monkeypatch.setattr(collector_roadmaps, "collect_pass", mock.AsyncMock())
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


def test_serve_requires_the_collector_identity(tmp_path: Path) -> None:
    """An uninitialized state directory must not start a listener."""
    with pytest.raises(cyclopts.ValidationError, match="Start 'ishiban collect"):
        cli.app(
            ["serve", "--state-directory", str(tmp_path)],
            exit_on_error=False,
            print_error=False,
        )


def test_serve_requires_the_explicit_web_root_entry_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit development root without index.html must not start a listener."""
    (tmp_path / "workspace.json").write_text(
        '{"workspaceId":"w1","selector":"leynos"}', encoding="utf-8"
    )
    assets = tmp_path / "web"
    assets.mkdir()
    listener = mock.Mock()
    monkeypatch.setattr(cli.uvicorn, "run", listener)
    with pytest.raises(cyclopts.ValidationError, match=r"does not contain index\.html"):
        cli.serve(
            directories=cli.CommandDirectories(state_directory=tmp_path),
            port=8877,
            web_root=assets,
        )
    listener.assert_not_called()


def test_serve_reports_a_missing_packaged_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A distribution without the browser bundle names both remedies."""
    (tmp_path / "workspace.json").write_text(
        '{"workspaceId":"w1","selector":"leynos"}', encoding="utf-8"
    )

    def missing() -> typ.NoReturn:
        """Stand in for a package that does not ship the browser bundle.

        Raises
        ------
        WebResourceError
            Always, as the real resolver does for an incomplete distribution.
        """
        message = "The packaged browser bundle has no index.html. Install a release."
        raise WebResourceError(message)

    monkeypatch.setattr(cli, "packaged_web_root", missing)
    listener = mock.Mock()
    monkeypatch.setattr(cli.uvicorn, "run", listener)
    with pytest.raises(cyclopts.ValidationError, match="Install a release"):
        cli.app(
            ["serve", "--state-directory", str(tmp_path), "--port", "8877"],
            exit_on_error=False,
            print_error=False,
        )
    listener.assert_not_called()


@pytest.mark.asyncio
async def test_serve_binds_loopback_with_the_saved_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, snapshot: SnapshotAssertion
) -> None:
    """The CLI constructs the real ASGI app but delegates only one local listener."""
    monkeypatch.chdir(tmp_path)
    assets = tmp_path / "web"
    assets.mkdir()
    (assets / "index.html").write_text("<title>Ishiban</title>", encoding="utf-8")
    (assets / "app.js").write_text("console.log('board');", encoding="utf-8")
    (tmp_path / "workspace.json").write_text(
        '{"workspaceId":"w1","selector":"leynos"}', encoding="utf-8"
    )
    store = Store(cli.database_url(tmp_path), "w1")
    await store.initialize()
    await store.close()
    listener = mock.Mock()
    monkeypatch.setattr(cli.uvicorn, "run", listener)
    cli.serve(
        directories=cli.CommandDirectories(state_directory=tmp_path),
        port=8877,
        web_root=assets,
    )
    listener.assert_called_once()
    invocation = listener.call_args
    assert invocation is not None, "The CLI must delegate to the ASGI listener."
    assert invocation.kwargs == snapshot, (
        "Listener options form a stable deployment contract."
    )
    assert invocation.kwargs["host"] == "127.0.0.1", (
        "The listener must remain on loopback."
    )
    assert invocation.kwargs["workers"] == 1, (
        "The local journal requires one API worker."
    )
    async with testing.ASGIConductor(invocation.args[0]) as conductor:
        response = await conductor.simulate_get("/api/v1/snapshot")
        assert response.json["workspaceId"] == "w1", (
            "The constructed app must use the collector's saved workspace."
        )
        assert response.json["workspaceSlug"] == "leynos", (
            "The workspace selector must survive the CLI boundary."
        )
        index = await conductor.simulate_get("/")
        assert index.text == "<title>Ishiban</title>", (
            "The explicit web root must serve its own entry document."
        )
        asset = await conductor.simulate_get("/app.js")
        assert asset.text == "console.log('board');", (
            "The explicit web root must serve the assets its entry references."
        )
    assert (tmp_path / "interface-state.key").is_file(), (
        "The server must persist its preference-signing identity."
    )


def test_serve_keeps_the_packaged_resource_alive_through_the_listener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A temporary extraction must outlive uvicorn.run, not the create_app call."""
    (tmp_path / "workspace.json").write_text(
        '{"workspaceId":"w1","selector":"leynos"}', encoding="utf-8"
    )
    assets = tmp_path / "packaged"
    assets.mkdir()
    (assets / "index.html").write_text("<title>Ishiban</title>", encoding="utf-8")
    events: list[str] = []

    @contextlib.contextmanager
    def resource() -> cabc.Iterator[Path]:
        """Record the packaged resource's entry and exit around the listener.

        Yields
        ------
        Path
            The fixture asset directory the real resolver would yield.
        """
        events.append("enter")
        try:
            yield assets
        finally:
            events.append("exit")

    def listener(_application: object, **_: object) -> None:
        """Record the listener call while the resource context is open."""
        events.append("serve")
        assert (assets / "index.html").is_file(), (
            "The asset directory must still exist while the server runs."
        )

    monkeypatch.setattr(cli, "packaged_web_root", resource)
    monkeypatch.setattr(cli.uvicorn, "run", listener)
    cli.serve(directories=cli.CommandDirectories(state_directory=tmp_path), port=8877)
    assert events == ["enter", "serve", "exit"], (
        "The packaged resource context must own the whole server lifetime."
    )
