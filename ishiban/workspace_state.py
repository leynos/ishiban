"""Discover the saved workspace marker and legacy working-directory state.

For example, an unreadable legacy marker remains distinguishable from an
absent one. The command chooses which advisory notice to present.
"""

import dataclasses as dc
import stat
import typing as typ

import msgspec

from ishiban.workspace_identity import AcceptedWorkspace, WorkspaceIdentity

if typ.TYPE_CHECKING:
    import pathlib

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
