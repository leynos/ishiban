"""Local collector and server entrypoints.

For example, ``ishiban collect --workspace leynos`` starts observation, and
``ishiban serve`` serves the same database and Bun-built interface on loopback.
"""

import pathlib
import typing as typ

import cyclopts
import msgspec
import uvicorn

from ishiban.api import create_app
from ishiban.collector import Collector, collector_lock
from ishiban.interface_state import load_signing_key
from ishiban.lody import read_catalogue
from ishiban.storage import Store
from ishiban.web_resources import WebResourceError, packaged_web_root

app = cyclopts.App(help="Read-only Lody engineering observatory.")


class WorkspaceConfig(msgspec.Struct, rename="camel"):
    """Persist a public workspace identity without any CLI credentials."""

    workspace_id: str
    selector: str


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


@app.command
def serve(
    *,
    state_directory: pathlib.Path = pathlib.Path(".ishiban"),
    port: int = 8765,
    web_root: pathlib.Path | None = None,
) -> None:
    """Serve the local board after starting a collector in another terminal.

    For example, ``ishiban serve --port 8765`` binds only to 127.0.0.1, and
    ``ishiban serve --web-root ./dist`` serves a development build. The
    installed package owns the production bundle, so the working directory
    never supplies it implicitly.

    Raises
    ------
    cyclopts.ValidationError
        If the collector identity or the browser assets are missing.
    """
    marker = state_directory / "workspace.json"
    if not marker.is_file():
        message = "Start 'ishiban collect --workspace leynos' before serving the board."
        _validation_error(message)
    config = msgspec.json.decode(marker.read_bytes(), type=WorkspaceConfig)
    if web_root is not None:
        _serve_board(config, _require_web_root(web_root), state_directory, port)
        return
    try:
        with packaged_web_root() as assets:
            _serve_board(config, assets, state_directory, port)
    except WebResourceError as error:
        message = str(error)
        raise cyclopts.ValidationError(
            exception_message=message, command_chain=("serve",)
        ) from error


def _validation_error(message: str) -> typ.NoReturn:
    """Raise the failure the ``serve`` command reports for unusable input.

    Raises
    ------
    cyclopts.ValidationError
        Validation error attributed to the ``serve`` command.
    """
    raise cyclopts.ValidationError(exception_message=message, command_chain=("serve",))


def _require_web_root(web_root: pathlib.Path) -> pathlib.Path:
    """Resolve an explicit development asset directory and validate its entry.

    Returns
    -------
    pathlib.Path
        Absolute asset directory holding ``index.html``.
    """
    assets = web_root.resolve()
    if not (assets / "index.html").is_file():
        message = f"The web root {assets} does not contain index.html."
        _validation_error(message)
    return assets


def _serve_board(
    config: WorkspaceConfig,
    assets: pathlib.Path,
    state_directory: pathlib.Path,
    port: int,
) -> None:
    """Run one local API worker against a validated asset directory.

    The caller keeps the asset directory alive for the whole call, so a
    package loader that extracted the bundle can remove it only after the
    server stops.
    """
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
