"""Present collector startup at the command line.

A conflict becomes a Cyclopts error. Only a published workspace announces
readiness and owns a diagnostics handler for the duration of collection.
"""

import contextlib
import typing as typ

import cyclopts

from ishiban import diagnostics, workspace_state

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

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


@contextlib.contextmanager
def reporting(*, has_catalogue: bool) -> cabc.Iterator[None]:
    """Announce startup and release the owned handler on every exit.

    Yields
    ------
    None
        For example, a saved identity permits startup without reporting a
        live connection to the primary catalogue.
    """
    status = "Workspace catalogue connected" if has_catalogue else "Workspace ready"
    print(f"{status}. Start 'ishiban serve' in another terminal.")
    diagnostics.configure_levels()
    handler = diagnostics.install_stderr_handler()
    try:
        yield
    finally:
        diagnostics.shut_down(handler)
