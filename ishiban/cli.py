"""Local collector and server entrypoints.

For example, ``ishiban collect --workspace leynos`` starts observation, and
``ishiban serve`` serves the same database and Bun-built interface on loopback.
"""

import contextlib
import os
import pathlib
import sys
import typing as typ

import cyclopts
import uvicorn
from sqlalchemy.engine import URL

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.observation import CataloguePage

from ishiban import workspace_console, workspace_identity, workspace_state
from ishiban.api import create_app
from ishiban.api_readers import ApiReaders
from ishiban.api_routes import AppConfig
from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_wiring import collector_lock
from ishiban.github_app_config import (
    CONFIG_FILENAME,
    DEFAULT_PEM_FILENAME,
    GitHubAppAuthError,
)
from ishiban.github_transport import build_github_app_transport
from ishiban.interface_state import load_signing_key
from ishiban.lody_source import LodySource
from ishiban.storage import Store
from ishiban.web_resources import WebResourceError, packaged_web_root
from ishiban.workspace_identity import WorkspaceConflict, WorkspaceIdentity
from ishiban.xdg_paths import (
    CONFIG_DIRECTORY_PARAMETER,
    STATE_DIRECTORY_PARAMETER,
    STATE_SPEC,
    default_xdg_directory,
    select_config_directory,
    select_state_directory,
)

APPLICATION_DIRECTORY = "ishiban"
XDG_STATE_HOME = "XDG_STATE_HOME"
UNRESOLVABLE_STATE_DIRECTORY = (
    "Cannot resolve the default state directory. Set an absolute "
    "XDG_STATE_HOME, set a non-empty absolute HOME, or pass "
    "a separate --state-directory."
)

app = cyclopts.App(help="Read-only Lody engineering observatory.")


def database_url(directory: pathlib.Path) -> URL:
    """Return an absolute SQLite URL; for example, use the shared state directory.

    Resolve relative overrides against the working directory. A URL object
    keeps characters such as ``?`` in the decoded path.

    Returns
    -------
    sqlalchemy.engine.URL
        Absolute SQLite URL for the chosen state directory.
    """
    database = directory.resolve() / "observatory.sqlite3"
    return URL.create("sqlite+aiosqlite", database=str(database))


def default_state_directory(
    environ: cabc.Mapping[str, str],
    *,
    command_chain: cabc.Sequence[str],
    home: cabc.Callable[[], pathlib.Path] = pathlib.Path.home,
) -> pathlib.Path:
    """Return the per-user default state directory without filesystem effects.

    Delegates to :func:`ishiban.xdg_paths.default_xdg_directory` with
    :data:`ishiban.xdg_paths.STATE_SPEC`.

    Returns
    -------
    pathlib.Path
        An absolute state directory independent of the working directory.

    Examples
    --------
    With ``XDG_STATE_HOME=/srv/state`` the result is ``/srv/state/ishiban``.
    """
    return default_xdg_directory(
        STATE_SPEC, environ, command_chain=command_chain, home=home
    )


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
    if directory is not None:
        return selected
    try:
        cwd = pathlib.Path.cwd()
    except OSError:
        print(
            "Cannot read the working directory. Skipping the legacy state check.",
            file=sys.stderr,
        )
    else:
        workspace_console.announce_legacy_state(selected, cwd=cwd, stream=sys.stderr)
    return selected


def _require_collector_github_transport(
    config_directory: pathlib.Path,
) -> GitHubAppTransport:
    """Validate GitHub App settings at ``collect`` startup or fail fast.

    Returns
    -------
    GitHubAppTransport
        Configured transport ready for collector PR batch lookups.

    Raises
    ------
    cyclopts.ValidationError
        If ``config.toml``, ``ISHIBAN_GITHUB_APP_ID``, or the ``0600`` PEM key
        is missing or invalid.
    """
    try:
        return build_github_app_transport(config_directory, environ=os.environ)
    except GitHubAppAuthError as error:
        config_path = config_directory / CONFIG_FILENAME
        pem_path = config_directory / DEFAULT_PEM_FILENAME
        message = (
            f"{error} Configure [github_app] with app_id in {config_path} and "
            f"an owner-only private key at {pem_path} "
            f"(for example 'chmod 600 {pem_path}'), or pass --no-github to "
            "disable GitHub lookups."
        )
        raise cyclopts.ValidationError(
            exception_message=message, command_chain=("collect",)
        ) from error


@app.command
async def collect(
    *,
    workspace: str = "leynos",
    state_directory: typ.Annotated[
        pathlib.Path | None, STATE_DIRECTORY_PARAMETER
    ] = None,
    config_directory: typ.Annotated[
        pathlib.Path | None, CONFIG_DIRECTORY_PARAMETER
    ] = None,
    github: bool = True,
) -> None:
    """Continuously observe one workspace without changing its Lody sessions.

    For example, ``ishiban collect --no-github`` leaves untitled PRs unclassified.
    """
    directory = _command_directory(state_directory, "collect")
    gh_transport = None
    if github:
        resolved_config_dir = select_config_directory(
            config_directory, environ=os.environ, command_chain=("collect",)
        )
        gh_transport = _require_collector_github_transport(resolved_config_dir)
    try:
        await collect_workspace(
            directory,
            workspace,
            CollectorOptions(github=github, github_transport=gh_transport),
        )
    finally:
        if gh_transport is not None:
            await gh_transport.close()


async def _discover_workspace(
    saved: WorkspaceIdentity | None,
    workspace: str,
    explicit: str | None,
    *,
    has_peers: bool,
) -> tuple[WorkspaceIdentity, CataloguePage | None]:
    """Resolve startup identity, consulting the primary only when needed.

    Returns
    -------
    tuple
        For example, an explicit identity allows startup without a page.
    """
    identity = workspace_identity.saved_collector_identity(
        saved, workspace, explicit, has_peers=has_peers
    )
    if identity:
        return WorkspaceIdentity(identity, workspace), None
    page = await LodySource(workspace).discover()
    return WorkspaceIdentity(page.workspace_id, workspace), page


@contextlib.asynccontextmanager
async def _prepared_store(
    directory: pathlib.Path,
    saved: WorkspaceIdentity | None,
    requested: WorkspaceIdentity,
) -> cabc.AsyncIterator[Store | WorkspaceConflict]:
    """Prepare the store under the caller's collector lock.

    Yields
    ------
    Store or WorkspaceConflict
        For example, a foreign workspace yields a conflict without opening
        a database. An accepted workspace stays open until collection ends.
    """
    decision = workspace_identity.decide_workspace(saved, requested)
    if isinstance(decision, WorkspaceConflict):
        yield decision
        return
    store = Store(database_url(directory), requested.workspace_id)
    try:
        await store.initialize()
        workspace_state.publish_workspace_config(directory, decision)
        yield store
    finally:
        await store.close()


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
    A corrupt or foreign marker stops startup before the store opens.
    """
    with collector_lock(directory):
        saved = workspace_console.read_marker(directory, "collect")
        requested, catalogue = await _discover_workspace(
            saved,
            workspace,
            workspace_id,
            has_peers=bool(options.supervision.additional_sources),
        )
        async with _prepared_store(directory, saved, requested) as outcome:
            if isinstance(outcome, WorkspaceConflict):
                workspace_console.reject_conflict(directory, outcome)
            with workspace_console.reporting(has_catalogue=catalogue is not None):
                worker = Collector.primary(outcome, workspace, options=options)
                await worker.run(catalogue)


@app.command
def serve(
    *,
    state_directory: typ.Annotated[
        pathlib.Path | None, STATE_DIRECTORY_PARAMETER
    ] = None,
    config_directory: typ.Annotated[
        pathlib.Path | None, CONFIG_DIRECTORY_PARAMETER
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
    resolved_config_dir = select_config_directory(
        config_directory, environ=os.environ, command_chain=("serve",)
    )
    config = workspace_console.read_marker(directory, "serve")
    if config is None:
        message = (
            f"No saved workspace identity in {directory.resolve()}. Start "
            "'ishiban collect --workspace leynos' before serving the board."
        )
        _validation_error(message)
    if web_root is not None:
        _serve_board(
            config,
            _board_config(
                _require_web_root(web_root), config, directory, resolved_config_dir
            ),
            directory,
            port,
        )
        return
    try:
        with packaged_web_root() as assets:
            _serve_board(
                config,
                _board_config(assets, config, directory, resolved_config_dir),
                directory,
                port,
            )
    except WebResourceError as error:
        message = str(error)
        raise cyclopts.ValidationError(
            exception_message=message, command_chain=("serve",)
        ) from error


def _board_config(
    assets: pathlib.Path,
    workspace: WorkspaceConfig,
    state_directory: pathlib.Path,
    config_directory: pathlib.Path,
) -> AppConfig:
    """Build one board configuration from the resolved directories and assets.

    Returns
    -------
    AppConfig
        The server configuration for this workspace and web bundle.
    """
    return AppConfig(
        assets=assets,
        workspace_slug=workspace.selector,
        cookie_secret=load_signing_key(state_directory),
        config_directory=config_directory,
    )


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
    config: WorkspaceIdentity,
    app_config: AppConfig,
    state_directory: pathlib.Path,
    port: int,
) -> None:
    """Run one local API worker against a validated asset directory.

    For example, keep extracted assets alive until the server stops.
    """
    store = Store(database_url(state_directory), config.workspace_id)
    uvicorn.run(
        create_app(
            store,
            app_config,
            sources=ApiReaders(workspace_slug=config.selector),
        ),
        host="127.0.0.1",
        port=port,
        workers=1,
        timeout_graceful_shutdown=3,
    )


if __name__ == "__main__":
    app()
