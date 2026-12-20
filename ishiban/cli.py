"""Local collector and server entrypoints.

For example, ``ishiban collect --workspace leynos`` starts observation, and
``ishiban serve`` serves the same database and Bun-built interface on loopback.
"""

import os
import pathlib
import sys
import typing as typ

import cyclopts
import msgspec
import uvicorn
from cyclopts import Parameter
from sqlalchemy.engine import URL

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.observation import CataloguePage

from ishiban import diagnostics
from ishiban.api import create_app
from ishiban.api_readers import ApiReaders
from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_wiring import collector_lock
from ishiban.interface_state import load_signing_key
from ishiban.lody_source import LodySource
from ishiban.storage import Store
from ishiban.web_resources import WebResourceError, packaged_web_root
from ishiban.workspace_state import (
    WorkspaceConfig,
    announce_legacy_state,
    read_workspace_config,
    require_workspace_identity,
    save_workspace_config,
    saved_collector_identity,
    working_directory,
)

APPLICATION_DIRECTORY = "ishiban"
XDG_STATE_HOME = "XDG_STATE_HOME"
UNRESOLVABLE_STATE_DIRECTORY = (
    "Cannot resolve the default state directory. Set an absolute "
    "XDG_STATE_HOME, set a non-empty absolute HOME, or pass "
    "a separate --state-directory."
)

# The omission marker lets Cyclopts distinguish an explicit override from the
# resolved default; the display shows the stated default instead of ``None``.
STATE_DIRECTORY_PARAMETER = Parameter(
    show_default=False,
    help=(
        "Private state directory. Default: $XDG_STATE_HOME/ishiban, or "
        "~/.local/state/ishiban when XDG_STATE_HOME is unset or invalid."
    ),
)

app = cyclopts.App(help="Read-only Lody engineering observatory.")


def database_url(directory: pathlib.Path) -> URL:
    """Return an absolute SQLite URL; for example, use the shared state directory.

    The directory is resolved against the process working directory, so an
    explicit relative override keeps its documented meaning. The URL object
    carries the decoded database path, so characters that are significant in
    a URL, such as ``?``, never depend on how a particular SQLAlchemy release
    escapes or unescapes a rendered string.

    Returns
    -------
    sqlalchemy.engine.URL
        Absolute SQLite URL for the chosen state directory.
    """
    database = directory.resolve() / "observatory.sqlite3"
    return URL.create("sqlite+aiosqlite", database=str(database))


def select_state_directory(
    explicit: pathlib.Path | None,
    *,
    environ: cabc.Mapping[str, str],
    command_chain: cabc.Sequence[str],
    home: cabc.Callable[[], pathlib.Path] = pathlib.Path.home,
) -> pathlib.Path:
    """Return the explicit override or the resolved default; no side effects.

    For example, an omitted option selects ``$XDG_STATE_HOME/ishiban`` while an
    explicit relative path is returned unchanged.

    Parameters
    ----------
    explicit : pathlib.Path or None
        The caller's ``--state-directory`` value, or None when it was omitted.
    environ : collections.abc.Mapping[str, str]
        Environment mapping to inspect; the commands pass ``os.environ``.
    command_chain : collections.abc.Sequence[str]
        The invoking command, used only to render a Cyclopts diagnostic.
    home : collections.abc.Callable[[], pathlib.Path], optional
        Provider for the fallback home directory when HOME is unset.

    Returns
    -------
    pathlib.Path
        The caller's path unchanged, or the resolved default.
    """
    if explicit is not None:
        return explicit
    return default_state_directory(environ, command_chain=command_chain, home=home)


def default_state_directory(
    environ: cabc.Mapping[str, str],
    *,
    command_chain: cabc.Sequence[str],
    home: cabc.Callable[[], pathlib.Path] = pathlib.Path.home,
) -> pathlib.Path:
    """Return the per-user default state directory without filesystem effects.

    The shared default belongs only to the CLI's ``collect`` and ``serve``
    commands. Standalone Alembic commands keep their separate
    repository-relative target. A non-empty absolute ``XDG_STATE_HOME`` wins;
    unset, empty and relative values are invalid under the XDG Base Directory
    Specification and fall back to ``~/.local/state/ishiban``. Neither ``~`` nor
    environment variables are expanded inside a configured value, and the
    result is neither created nor resolved.

    Parameters
    ----------
    environ : collections.abc.Mapping[str, str]
        Environment mapping to inspect; the commands pass ``os.environ``.
    command_chain : collections.abc.Sequence[str]
        The invoking command, used only to render a Cyclopts diagnostic.
    home : collections.abc.Callable[[], pathlib.Path], optional
        Provider for the fallback home directory when HOME is unset.

    Returns
    -------
    pathlib.Path
        An absolute state directory independent of the working directory.

    Notes
    -----
    An unusable environment raises ``cyclopts.ValidationError`` through
    :func:`_home_directory`.

    Examples
    --------
    With ``XDG_STATE_HOME=/srv/state`` the result is ``/srv/state/ishiban``.
    """
    configured = environ.get(XDG_STATE_HOME)
    if configured:
        state_root = pathlib.Path(configured)
        if state_root.is_absolute():
            return state_root / APPLICATION_DIRECTORY
    home_directory = _home_directory(environ, command_chain=command_chain, home=home)
    return home_directory / ".local" / "state" / APPLICATION_DIRECTORY


def _home_directory(
    environ: cabc.Mapping[str, str],
    *,
    command_chain: cabc.Sequence[str],
    home: cabc.Callable[[], pathlib.Path],
) -> pathlib.Path:
    """Return an absolute home directory or reject an unusable environment.

    Returns
    -------
    pathlib.Path
        The configured home directory.

    Raises
    ------
    cyclopts.ValidationError
        If HOME is empty or relative, or no home directory can be determined.
    """
    configured = environ.get("HOME")
    if configured is None:
        try:
            home_directory = home()
        except RuntimeError as error:
            raise cyclopts.ValidationError(
                exception_message=UNRESOLVABLE_STATE_DIRECTORY,
                command_chain=command_chain,
            ) from error
    else:
        home_directory = pathlib.Path(configured)
    if not home_directory.is_absolute():
        raise cyclopts.ValidationError(
            exception_message=UNRESOLVABLE_STATE_DIRECTORY,
            command_chain=command_chain,
        )
    return home_directory


def _command_directory(directory: pathlib.Path | None, command: str) -> pathlib.Path:
    """Resolve a shared command directory and announce any omitted legacy state.

    Returns
    -------
    pathlib.Path
        For example, both commands honour the same explicit override.
    """
    selected = select_state_directory(
        directory, environ=os.environ, command_chain=(command,)
    )
    if directory is None:
        announce_legacy_state(selected, cwd=working_directory(), stream=sys.stderr)
    return selected


@app.command
async def collect(
    *,
    workspace: str = "leynos",
    state_directory: typ.Annotated[
        pathlib.Path | None, STATE_DIRECTORY_PARAMETER
    ] = None,
    github: bool = True,
) -> None:
    """Continuously observe one workspace without changing its Lody sessions.

    For example, ``ishiban collect --no-github`` leaves untitled PRs unclassified.
    """
    directory = _command_directory(state_directory, "collect")
    await collect_workspace(directory, workspace, CollectorOptions(github=github))


async def _discover_workspace(
    workspace: str, identity: str | None
) -> tuple[WorkspaceConfig, CataloguePage | None]:
    """Contact the primary catalogue only when an identity is needed.

    Returns
    -------
    tuple
        For example, an explicit identity allows startup without a page.
    """
    if identity:
        return WorkspaceConfig(identity, workspace), None
    page = await LodySource(workspace).discover()
    return WorkspaceConfig(page.workspace_id, workspace), page


def _announce_workspace(catalogue: CataloguePage | None) -> None:
    """Report readiness, distinguishing a discovered catalogue from a saved ID."""
    status = "Workspace catalogue connected" if catalogue else "Workspace ready"
    print(f"{status}. Start 'ishiban serve' in another terminal.")


async def collect_workspace(
    directory: pathlib.Path,
    workspace: str,
    options: CollectorOptions,
    *,
    workspace_id: str | None = None,
) -> None:
    """Start all configured workers under the existing state-directory lock.

    For example, a configured multi-source installation can start against its
    saved workspace ID even when the primary observer is unavailable.
    """
    with collector_lock(directory):
        identity = saved_collector_identity(
            directory,
            workspace,
            workspace_id,
            has_peers=bool(options.additional_sources),
        )
        config, catalogue = await _discover_workspace(workspace, identity)
        require_workspace_identity(
            directory, workspace, config.workspace_id, command_chain=("collect",)
        )
        store = Store(database_url(directory), config.workspace_id)
        try:
            await store.initialize()
            save_workspace_config(directory, config)
            _announce_workspace(catalogue)
            diagnostics.configure_levels()
            handler = diagnostics.install_stderr_handler()
            try:
                await Collector.primary(store, workspace, options=options).run(
                    catalogue
                )
            finally:
                diagnostics.shut_down(handler)
        finally:
            await store.close()


@app.command
def serve(
    *,
    state_directory: typ.Annotated[
        pathlib.Path | None, STATE_DIRECTORY_PARAMETER
    ] = None,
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
    directory = _command_directory(state_directory, "serve")
    try:
        config = read_workspace_config(directory)
    except msgspec.DecodeError as error:
        message = (
            f"Cannot read the saved workspace identity in {directory.resolve()}. "
            "Restore workspace.json from a backup, or pass the --state-directory "
            "that holds this workspace."
        )
        raise cyclopts.ValidationError(
            exception_message=message, command_chain=("serve",)
        ) from error
    if config is None:
        message = (
            f"No saved workspace identity in {directory.resolve()}. Start "
            "'ishiban collect --workspace leynos' before serving the board."
        )
        _validation_error(message)
    if web_root is not None:
        _serve_board(config, _require_web_root(web_root), directory, port)
        return
    try:
        with packaged_web_root() as assets:
            _serve_board(config, assets, directory, port)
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
            sources=ApiReaders(workspace_slug=config.selector),
            cookie_secret=load_signing_key(state_directory),
        ),
        host="127.0.0.1",
        port=port,
        workers=1,
        timeout_graceful_shutdown=3,
    )


if __name__ == "__main__":
    app()
