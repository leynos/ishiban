"""Discover the saved workspace marker and legacy working-directory state.

For example, ``collect`` refuses a marker that names another workspace, while
``announce_legacy_state`` writes at most one advisory migration notice to a
caller-supplied stream.
"""

import dataclasses as dc
import pathlib
import stat
import typing as typ

import cyclopts
import msgspec

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MARKER_FILENAME = "workspace.json"
LEGACY_DIRECTORY_NAME = ".ishiban"


class WorkspaceConfig(msgspec.Struct, rename="camel"):
    """Persist a public workspace identity without any CLI credentials."""

    workspace_id: str
    selector: str


@dc.dataclass(frozen=True, slots=True)
class LegacyState:
    """Untouched working-directory state that the resolved default omits.

    Attributes
    ----------
    directory : pathlib.Path or None
        The legacy directory worth reporting, or None when there is nothing to
        report.
    is_readable : bool
        False when the working directory or the legacy path could not be
        inspected. An advisory notice may ignore this, but no caller may
        present an unreadable probe as confirmed absence.
    """

    directory: pathlib.Path | None = None
    is_readable: bool = True


def read_workspace_config(directory: pathlib.Path) -> WorkspaceConfig | None:
    """Read the saved workspace identity without creating or replacing it.

    Parameters
    ----------
    directory : pathlib.Path
        The state directory that may contain a workspace marker.

    Returns
    -------
    WorkspaceConfig or None
        The saved identity, or None when no marker file exists.

    Notes
    -----
    A marker that is not a valid workspace identity propagates the decoder's
    ``msgspec.DecodeError`` so callers decide whether to reject or report it.
    """
    marker = directory / MARKER_FILENAME
    if not marker.is_file():
        return None
    return msgspec.json.decode(marker.read_bytes(), type=WorkspaceConfig)


def collector_workspace_config(
    directory: pathlib.Path, command_chain: cabc.Sequence[str]
) -> WorkspaceConfig | None:
    """Validate the saved marker before discovery or multi-source startup.

    Returns
    -------
    WorkspaceConfig or None
        For example, a first run has no prior identity to restore.

    Raises
    ------
    cyclopts.ValidationError
        If the saved identity cannot be decoded.
    """
    try:
        return read_workspace_config(directory)
    except msgspec.DecodeError as error:
        message = (
            f"Cannot read the saved workspace identity in {directory}. The "
            "existing state is left untouched; pass a separate "
            "--state-directory for this workspace."
        )
        raise cyclopts.ValidationError(
            exception_message=message, command_chain=command_chain
        ) from error


def saved_collector_identity(
    directory: pathlib.Path, selector: str, explicit: str | None, *, has_peers: bool
) -> str | None:
    """Select an explicit identity or a matching saved multi-source identity.

    Returns
    -------
    str or None
        For example, a single-source startup still discovers its workspace.
    """
    if explicit is not None or not has_peers:
        return explicit
    saved = collector_workspace_config(directory, ("collect",))
    return saved.workspace_id if saved and saved.selector == selector else None


def save_workspace_config(directory: pathlib.Path, config: WorkspaceConfig) -> None:
    """Publish the validated identity atomically after store initialization.

    For example, readers never see a partially written workspace marker.
    """
    marker = directory / MARKER_FILENAME
    temporary = marker.with_suffix(".tmp")
    temporary.write_bytes(msgspec.json.encode(config))
    temporary.replace(marker)


def require_workspace_identity(
    directory: pathlib.Path,
    workspace: str,
    workspace_id: str,
    *,
    command_chain: cabc.Sequence[str],
) -> None:
    """Refuse to replace an unreadable or foreign workspace identity.

    Parameters
    ----------
    directory : pathlib.Path
        The state directory selected for this collector run.
    workspace : str
        The workspace selector requested on the command line.
    workspace_id : str
        The opaque workspace identity reported by the catalogue.
    command_chain : collections.abc.Sequence[str]
        The invoking command, used only to render a Cyclopts diagnostic.

    Raises
    ------
    cyclopts.ValidationError
        If the marker is undecodable or names a different workspace.
    """
    saved = collector_workspace_config(directory, command_chain)
    if saved is None or saved.workspace_id == workspace_id:
        return
    message = (
        f"The state directory {directory} belongs to workspace "
        f"{saved.selector!r} ({saved.workspace_id}); it will not be replaced "
        f"by {workspace!r} ({workspace_id}). Pass a separate "
        "--state-directory for each workspace."
    )
    raise cyclopts.ValidationError(
        exception_message=message, command_chain=command_chain
    )


def working_directory() -> pathlib.Path | None:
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


def probe_legacy_state(cwd: pathlib.Path, resolved: pathlib.Path) -> LegacyState:
    """Look for a working-directory marker that the resolved default omits.

    Parameters
    ----------
    cwd : pathlib.Path
        Working directory supplied by the caller; this function never reads the
        implicit process directory.
    resolved : pathlib.Path
        The state directory the command selected.

    Returns
    -------
    LegacyState
        The legacy directory worth reporting, nothing to report, or an
        unreadable result when the filesystem could not be inspected.
    """
    legacy = cwd / LEGACY_DIRECTORY_NAME
    try:
        metadata = (legacy / MARKER_FILENAME).stat()
    except FileNotFoundError:
        return LegacyState()
    except OSError:
        # ``Path.is_file`` would report an inaccessible marker as absent; the
        # typed result keeps an inspection failure distinguishable.
        return LegacyState(is_readable=False)
    if not stat.S_ISREG(metadata.st_mode):
        return LegacyState()
    try:
        if legacy.resolve() == resolved.resolve():
            return LegacyState()
    except OSError:
        return LegacyState(is_readable=False)
    return LegacyState(directory=legacy)


def legacy_state_notice(state: LegacyState, resolved: pathlib.Path) -> str | None:
    """Return one advisory migration notice for a legacy-state probe.

    Parameters
    ----------
    state : LegacyState
        The result of :func:`probe_legacy_state`.
    resolved : pathlib.Path
        The state directory the command selected.

    Returns
    -------
    str or None
        The notice text, or None when there is nothing to report.
    """
    if state.directory is None:
        return None
    return (
        f"Legacy state found in {state.directory}; the default is now {resolved}. "
        f"Move that directory, or pass '--state-directory {state.directory}' to "
        "keep using it. See the users' guide for migration steps."
    )


def announce_legacy_state(
    resolved: pathlib.Path, *, cwd: pathlib.Path | None, stream: typ.TextIO
) -> None:
    """Write at most one advisory notice; never fail a usable command.

    Parameters
    ----------
    resolved : pathlib.Path
        The state directory the command selected.
    cwd : pathlib.Path or None
        The caller's working directory, or None when it is unavailable.
    stream : typing.TextIO
        Destination for the advisory notice; the commands pass stderr.
    """
    if cwd is None:
        return
    state = probe_legacy_state(cwd, resolved)
    if not state.is_readable:
        return
    notice = legacy_state_notice(state, resolved)
    if notice is not None:
        print(notice, file=stream)
