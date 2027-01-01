"""Keep one user's collectors from observing the same workspace twice.

Attaching an observer is by far the most expensive Lody operation. The journal
lock covers one state directory, so two directories could each hold a stream.
This lock covers the canonical workspace, whatever directory or selector the
operator chose.

The operating system releases the lock when its process ends, even after a
crash. No timeout or clean-up step is needed. It never blocks a waiting
process and is separate from the lock that protects the budget file.
"""

import contextlib
import fcntl
import os
import typing as typ

import msgspec

from ishiban.lody_admission import ACTIVE
from ishiban.lody_budget import opaque

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

_RECORD_LIMIT = 8_192


class Holder(msgspec.Struct, frozen=True, rename="camel"):
    """Say which local process observes a workspace, for the operator only."""

    pid: int
    state_directory: str


class ObserverHeldError(Exception):
    """Another local collector already observes this workspace."""

    def __init__(self, holder: Holder | None) -> None:
        """Keep the holder when its record could be read."""
        super().__init__("Another collector already observes this workspace.")
        self.holder = holder


@contextlib.contextmanager
def observer_ownership(
    workspace_id: str, state_directory: pathlib.Path
) -> cabc.Iterator[None]:
    """Own observation of one verified workspace until the block ends.

    The scope is the shared budget's: one user, host and state root. Code that
    runs without a shared budget has no such scope and is not restricted.

    Yields
    ------
    None
        For example, a collector holds it across every reconnection.

    Raises
    ------
    ObserverHeldError
        If another process holds the workspace.
    """
    admission = ACTIVE.get()
    if admission is None:
        yield
        return
    root = admission.directory.parent / "observers"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / f"{opaque(workspace_id)}.lock"
    # Never unlink this file. A process could then lock a name others cannot see.
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    with os.fdopen(descriptor, "r+b") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ObserverHeldError(_holder(handle)) from None
        _record(handle, Holder(os.getpid(), str(state_directory.resolve())))
        try:
            yield
        finally:
            handle.truncate(0)


def _record(handle: typ.BinaryIO, holder: Holder) -> None:
    """Replace whatever a crashed holder left behind."""
    handle.truncate(0)
    handle.write(msgspec.json.encode(holder))
    handle.flush()


def _holder(handle: typ.BinaryIO) -> Holder | None:
    """Read who holds the lock.

    Returns
    -------
    Holder or None
        None if the holder has not finished writing its record.
    """
    try:
        return msgspec.json.decode(handle.read(_RECORD_LIMIT), type=Holder)
    except msgspec.DecodeError:
        return None
