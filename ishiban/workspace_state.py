"""Discover the saved workspace marker and legacy working-directory state.

For example, ``collect`` refuses a marker that names another workspace, while
``announce_legacy_state`` writes at most one advisory migration notice to a
caller-supplied stream.
"""

import dataclasses as dc
import pathlib
import stat
import typing as typ

import msgspec

from ishiban.workspace_identity import AcceptedWorkspace, WorkspaceIdentity

MARKER_FILENAME = "workspace.json"
LEGACY_DIRECTORY_NAME = ".ishiban"


class WorkspaceMarkerError(ValueError):
    """The saved workspace marker is unreadable or invalid."""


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


def read_workspace_config(directory: pathlib.Path) -> WorkspaceIdentity | None:
    """Read the saved workspace identity without creating or replacing it.

    Parameters
    ----------
    directory : pathlib.Path
        The state directory that may contain a workspace marker.

    Returns
    -------
    WorkspaceIdentity or None
        The saved identity, or None when no marker file exists.

    Raises
    ------
    WorkspaceMarkerError
        If the marker is a symbolic link, another non-regular file, or cannot
        be read or decoded as a workspace identity.
    """
    marker = directory / MARKER_FILENAME
    try:
        # Atomic publication replaces the directory entry, not a link target.
        metadata = marker.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise WorkspaceMarkerError from error
    if not stat.S_ISREG(metadata.st_mode):
        raise WorkspaceMarkerError
    try:
        config = msgspec.json.decode(marker.read_bytes(), type=WorkspaceConfig)
        return WorkspaceIdentity(config.workspace_id, config.selector)
    except (OSError, msgspec.DecodeError) as error:
        raise WorkspaceMarkerError from error


def publish_workspace_config(
    directory: pathlib.Path, decision: AcceptedWorkspace
) -> None:
    """Atomically publish the identity supplied by the caller.

    The caller holds collector_lock and supplies the accepted decision for
    the latest marker. For example, collect keeps that lock from the marker
    check through store initialization and publication.
    """
    identity = decision.identity
    config = WorkspaceConfig(identity.workspace_id, identity.selector)
    marker = directory / MARKER_FILENAME
    temporary = marker.with_suffix(".tmp")
    temporary.write_bytes(msgspec.json.encode(config))
    temporary.replace(marker)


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
