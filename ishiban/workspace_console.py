"""Present collector startup at the command line.

A conflict becomes a Cyclopts error. Only a published workspace announces
readiness.
"""

import contextlib
import math
import typing as typ

import cyclopts

from ishiban import workspace_state
from ishiban.observer_ownership import ObserverHeldError, observer_ownership

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.lody_admission import DeferredError
    from ishiban.workspace_identity import WorkspaceConflict, WorkspaceIdentity


def read_marker(
    directory: pathlib.Path, command: typ.Literal["collect", "serve"]
) -> WorkspaceIdentity | None:
    """Read a marker and report a command-specific remedy if it is unusable.

    Returns
    -------
    WorkspaceIdentity or None
        For example, a first run has no prior identity to restore.

    Raises
    ------
    cyclopts.ValidationError
        If the saved identity cannot be read or decoded.
    """
    try:
        return workspace_state.read_workspace_config(directory)
    except workspace_state.WorkspaceMarkerError as error:
        if command == "serve":
            directory = directory.resolve()
            remedy = (
                "Restore workspace.json from a backup, or pass the "
                "--state-directory that holds this workspace."
            )
        else:
            remedy = (
                "The existing state is left untouched; pass a separate "
                "--state-directory for this workspace."
            )
        message = f"Cannot read the saved workspace identity in {directory}. {remedy}"
        raise cyclopts.ValidationError(
            exception_message=message, command_chain=(command,)
        ) from error


def reject_conflict(
    directory: pathlib.Path, conflict: WorkspaceConflict
) -> typ.NoReturn:
    """Explain how to keep the two workspaces separate.

    Raises
    ------
    cyclopts.ValidationError
        For example, a changed ID needs a separate state directory even
        when the selector is unchanged.
    """
    saved, requested = conflict.saved, conflict.requested
    message = (
        f"The state directory {directory} belongs to workspace "
        f"{saved.selector!r} ({saved.workspace_id}); it will not be replaced "
        f"by {requested.selector!r} ({requested.workspace_id}). Pass a "
        "separate --state-directory for each workspace."
    )
    raise cyclopts.ValidationError(
        exception_message=message, command_chain=("collect",)
    )


def reject_deferred(workspace: str, error: DeferredError) -> typ.NoReturn:
    """Explain a first start that cannot yet identify its workspace.

    Raises
    ------
    cyclopts.ValidationError
        For example, a collector in a new directory started just after another.
    """
    wait = error.retry_after
    # Without an estimate, waiting may not help, so only the cause is stated.
    retry = "" if wait is None else f" If not, try again in {math.ceil(wait)} seconds."
    message = (
        f"Cannot identify workspace {workspace!r}. {error} Another collector may "
        f"already observe the workspace.{retry}"
    )
    raise cyclopts.ValidationError(
        exception_message=message, command_chain=("collect",)
    ) from error


@contextlib.contextmanager
def sole_observer(directory: pathlib.Path, workspace_id: str) -> cabc.Iterator[None]:
    """Hold the workspace, or explain which collector already observes it.

    Yields
    ------
    None
        Ownership lasts across every reconnection in the block.

    Raises
    ------
    cyclopts.ValidationError
        If another local collector holds the workspace.
    """
    try:
        with observer_ownership(workspace_id, directory):
            yield
    except ObserverHeldError as error:
        holder = error.holder
        where = (
            f" It is process {holder.pid} and uses {holder.state_directory}."
            if holder is not None
            else ""
        )
        message = (
            f"Another collector already observes workspace {workspace_id}.{where} "
            "It continues unchanged. Serve its state directory, or stop it before "
            "you start this one."
        )
        raise cyclopts.ValidationError(
            exception_message=message, command_chain=("collect",)
        ) from error


def announce_ready(*, has_catalogue: bool) -> None:
    """Tell the operator that collection has started.

    For example, a saved identity permits startup without reporting a live
    connection to the primary catalogue.
    """
    status = "Workspace catalogue connected" if has_catalogue else "Workspace ready"
    print(f"{status}. Start 'ishiban serve' in another terminal.")


def legacy_state_notice(
    state: workspace_state.LegacyState, resolved: pathlib.Path
) -> str | None:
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
    resolved: pathlib.Path, *, cwd: pathlib.Path, stream: typ.TextIO
) -> None:
    """Write at most one advisory notice; never fail a usable command.

    Parameters
    ----------
    resolved : pathlib.Path
        The state directory the command selected.
    cwd : pathlib.Path
        The working directory already obtained by the caller.
    stream : typing.TextIO
        Destination for the advisory notice; the commands pass stderr.
    """
    state = workspace_state.probe_legacy_state(cwd, resolved)
    if not state.is_readable:
        return
    notice = legacy_state_notice(state, resolved)
    if notice is not None:
        print(notice, file=stream)
