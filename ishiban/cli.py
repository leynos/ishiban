"""Local collector and server entrypoints.

For example, ``ishiban collect --workspace leynos`` starts observation, and
``ishiban serve`` serves the same database and Bun-built interface on loopback.
"""

import dataclasses as dc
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

    from ishiban.github_app_transport import GitHubAppTransport

from ishiban.api import AppConfig, create_app
from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_wiring import collector_lock
from ishiban.github_app_config import (
    CONFIG_FILENAME,
    DEFAULT_PEM_FILENAME,
    GitHubAppAuthError,
)
from ishiban.github_transport import build_github_app_transport
from ishiban.interface_state import load_signing_key
from ishiban.lody import read_catalogue
from ishiban.storage import Store
from ishiban.web_resources import WebResourceError, packaged_web_root
from ishiban.workspace_state import (
    MARKER_FILENAME,
    WorkspaceConfig,
    announce_legacy_state,
    read_workspace_config,
    require_workspace_identity,
)
from ishiban.xdg_paths import (
    STATE_SPEC,
    default_xdg_directory,
    select_cache_directory,
    select_config_directory,
    select_state_directory,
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
CONFIG_DIRECTORY_PARAMETER = Parameter(
    show_default=False,
    help=(
        "Configuration directory. Default: $XDG_CONFIG_HOME/ishiban, or "
        "~/.config/ishiban when XDG_CONFIG_HOME is unset or invalid."
    ),
)
CACHE_DIRECTORY_PARAMETER = Parameter(
    show_default=False,
    help=(
        "Disposable cache directory. Default: $XDG_CACHE_HOME/ishiban, or "
        "~/.cache/ishiban when XDG_CACHE_HOME is unset or invalid."
    ),
)


@Parameter(name="*")
@dc.dataclass(frozen=True, slots=True)
class ServeDirectories:
    """Flattened XDG state, config, and cache directory flags for ``serve``."""

    state_directory: typ.Annotated[pathlib.Path | None, STATE_DIRECTORY_PARAMETER] = (
        None
    )
    config_directory: typ.Annotated[pathlib.Path | None, CONFIG_DIRECTORY_PARAMETER] = (
        None
    )
    cache_directory: typ.Annotated[pathlib.Path | None, CACHE_DIRECTORY_PARAMETER] = (
        None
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


def _working_directory() -> pathlib.Path | None:
    """Return the process working directory, or None when it is unavailable.

    Returns
    -------
    pathlib.Path or None
        The current directory, or None when it cannot be read.
    """
    try:
        return pathlib.Path.cwd()
    except OSError:
        return None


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
    directory = select_state_directory(
        state_directory, environ=os.environ, command_chain=("collect",)
    )
    resolved_config_dir = select_config_directory(
        config_directory, environ=os.environ, command_chain=("collect",)
    )
    gh_transport = (
        _require_collector_github_transport(resolved_config_dir) if github else None
    )
    if state_directory is None:
        announce_legacy_state(directory, cwd=_working_directory(), stream=sys.stderr)
    try:
        with collector_lock(directory):
            catalogue = await read_catalogue(workspace)
            require_workspace_identity(
                directory,
                workspace,
                catalogue.workspace_id,
                command_chain=("collect",),
            )
            config = WorkspaceConfig(
                workspace_id=catalogue.workspace_id, selector=workspace
            )
            store = Store(database_url(directory), catalogue.workspace_id)
            await store.initialize()
            marker = directory / MARKER_FILENAME
            temporary = marker.with_suffix(".tmp")
            temporary.write_bytes(msgspec.json.encode(config))
            temporary.replace(marker)
            print(
                "Workspace catalogue connected. "
                "Start 'ishiban serve' in another terminal."
            )
            try:
                await Collector(
                    store,
                    workspace,
                    options=CollectorOptions(
                        github=github,
                        github_transport=(
                            None if gh_transport is None else gh_transport.read_pr_batch
                        ),
                    ),
                ).run(catalogue)
            finally:
                await store.close()
    finally:
        if gh_transport is not None:
            await gh_transport.close()


@app.command
def serve(
    *,
    directories: ServeDirectories | None = None,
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
    dirs = directories or ServeDirectories()
    directory = select_state_directory(
        dirs.state_directory, environ=os.environ, command_chain=("serve",)
    )
    resolved_config_dir = select_config_directory(
        dirs.config_directory, environ=os.environ, command_chain=("serve",)
    )
    resolved_cache_dir = select_cache_directory(
        dirs.cache_directory, environ=os.environ, command_chain=("serve",)
    )
    if dirs.state_directory is None:
        announce_legacy_state(directory, cwd=_working_directory(), stream=sys.stderr)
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
        _serve_board(
            config,
            _board_config(
                _require_web_root(web_root), config, directory, resolved_config_dir, resolved_cache_dir
            ),
            directory,
            port,
        )
        return
    try:
        with packaged_web_root() as assets:
            _serve_board(
                config,
                _board_config(assets, config, directory, resolved_config_dir, resolved_cache_dir),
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
    cache_directory: pathlib.Path,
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
        cache_directory=cache_directory,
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
    config: WorkspaceConfig,
    app_config: AppConfig,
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
        create_app(store, app_config),
        host="127.0.0.1",
        port=port,
        workers=1,
        timeout_graceful_shutdown=3,
    )


if __name__ == "__main__":
    app()
