"""Local collector, server and status-feed export entrypoints.

For example, ``ishiban collect --workspace leynos`` starts observation,
``ishiban serve`` serves the same database and Bun-built interface on loopback,
and ``ishiban export`` writes a static status feed from that database.
"""

import asyncio
import dataclasses as dc
import datetime as dt
import pathlib

import cyclopts
import msgspec
import uvicorn

from ishiban.api import create_app
from ishiban.collector import Collector, collector_lock
from ishiban.interface_state import load_signing_key
from ishiban.lody import read_catalogue
from ishiban.status_feed import FeedOptions, build_status_feed, write_feed_files
from ishiban.status_feed.evidence import DEFAULT_STALE_AFTER_SECONDS
from ishiban.storage import Store

app = cyclopts.App(help="Read-only Lody engineering observatory.")


class WorkspaceConfig(msgspec.Struct, rename="camel"):
    """Persist a public workspace identity without any CLI credentials."""

    workspace_id: str
    selector: str


@cyclopts.Parameter(name="*")
@dc.dataclass(frozen=True, kw_only=True, slots=True)
class ExportOptions:
    """Choose where the status feed is written and what it contains.

    Cyclopts flattens these fields into ``ishiban export`` flags; for example,
    ``--html --stale-after 600`` sets ``html`` and ``stale_after``.
    """

    output_directory: pathlib.Path | None = None
    """Directory for the feed files; defaults to ``export`` in the state directory."""

    html: bool = False
    """Also write a self-contained ``index.html`` rendering of the feed."""

    stale_after: int = DEFAULT_STALE_AFTER_SECONDS
    """Seconds without a collector journal write before evidence reads as stale."""

    include_archived: bool = False
    """Export archived and removed sessions instead of only counting them."""


def database_url(directory: pathlib.Path) -> str:
    """Return an absolute SQLite URL; for example, use the shared state directory.

    Returns
    -------
    str
        Absolute SQLite URL for the chosen state directory.
    """
    return f"sqlite+aiosqlite:///{directory.resolve() / 'observatory.sqlite3'}"


@app.command
async def collect(
    *,
    workspace: str = "leynos",
    state_directory: pathlib.Path = pathlib.Path(".ishiban"),
    github: bool = True,
) -> None:
    """Continuously observe one workspace without changing its Lody sessions.

    For example, ``ishiban collect --no-github`` leaves untitled PRs unclassified.
    """
    with collector_lock(state_directory):
        catalogue = await read_catalogue(workspace)
        config = WorkspaceConfig(
            workspace_id=catalogue.workspace_id, selector=workspace
        )
        store = Store(database_url(state_directory), catalogue.workspace_id)
        await store.initialize()
        marker = state_directory / "workspace.json"
        temporary = marker.with_suffix(".tmp")
        temporary.write_bytes(msgspec.json.encode(config))
        temporary.replace(marker)
        print(
            "Workspace catalogue connected. Start 'ishiban serve' in another terminal."
        )
        try:
            await Collector(store, workspace, github=github).run(catalogue)
        finally:
            await store.close()


def _saved_workspace(
    state_directory: pathlib.Path, command: str, purpose: str
) -> WorkspaceConfig:
    """Load the identity that ``collect`` saved for the other commands.

    For example, ``_saved_workspace(directory, "serve", "serving the board")``
    names the blocked command and its purpose when the identity is missing.

    Returns
    -------
    WorkspaceConfig
        The collector's workspace identity and selector.

    Raises
    ------
    cyclopts.ValidationError
        If no collector has run against this state directory.
    """
    marker = state_directory / "workspace.json"
    if not marker.is_file():
        message = f"Start 'ishiban collect --workspace leynos' before {purpose}."
        raise cyclopts.ValidationError(
            exception_message=message, command_chain=(command,)
        )
    return msgspec.json.decode(marker.read_bytes(), type=WorkspaceConfig)


@app.command
async def export(
    *,
    state_directory: pathlib.Path = pathlib.Path(".ishiban"),
    options: ExportOptions | None = None,
) -> None:
    """Write a static status feed from the collector's retained observations.

    For example, ``ishiban export --html`` writes ``latest.json`` and
    ``index.html`` to ``.ishiban/export``. The command reads local state only:
    it never contacts Lody, GitHub or any upload destination.

    Raises
    ------
    cyclopts.ValidationError
        If the collector state is missing or ``stale_after`` is not positive.
    """
    options = options or ExportOptions()
    if options.stale_after <= 0:
        raise cyclopts.ValidationError(
            exception_message="--stale-after must be a positive number of seconds.",
            command_chain=("export",),
        )
    config = _saved_workspace(state_directory, "export", "exporting the status feed")
    store = Store(database_url(state_directory), config.workspace_id)
    await store.initialize(migrate=False)
    try:
        # Read the heartbeat first: a write landing between the two reads then
        # makes the evidence look older, never fresher, than the snapshot.
        last_journal_write_at = await store.last_journal_write()
        snapshot = await store.activity_snapshot()
    finally:
        await store.close()
    feed = build_status_feed(
        snapshot,
        last_journal_write_at,
        FeedOptions(
            workspace_slug=config.selector,
            exported_at=dt.datetime.now(dt.UTC),
            stale_after_seconds=options.stale_after,
            include_archived=options.include_archived,
        ),
    )
    written = await asyncio.to_thread(
        write_feed_files,
        feed,
        options.output_directory or state_directory / "export",
        with_page=options.html,
    )
    print(
        f"Exported {feed.counts.exported} tasks with {feed.evidence.status} "
        f"evidence to {', '.join(str(path) for path in written)}."
    )


@app.command
def serve(
    *, state_directory: pathlib.Path = pathlib.Path(".ishiban"), port: int = 8765
) -> None:
    """Serve the local board after starting a collector in another terminal.

    For example, ``ishiban serve --port 8765`` binds only to 127.0.0.1.

    Raises
    ------
    cyclopts.ValidationError
        If the collector identity or built UI is missing.
    """
    config = _saved_workspace(state_directory, "serve", "serving the board")
    assets = pathlib.Path("dist").resolve()
    if not (assets / "index.html").is_file():
        message = "Build the browser interface first with 'bun run build'."
        raise cyclopts.ValidationError(
            exception_message=message, command_chain=("serve",)
        )
    store = Store(database_url(state_directory), config.workspace_id)
    uvicorn.run(
        create_app(
            store,
            assets,
            workspace_slug=config.selector,
            cookie_secret=load_signing_key(state_directory),
        ),
        host="127.0.0.1",
        port=port,
        workers=1,
        timeout_graceful_shutdown=3,
    )


if __name__ == "__main__":
    app()
