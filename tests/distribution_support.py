"""Shared plumbing for tests that run real distribution installs and servers."""

import contextlib
import socket
import sqlite3
import time
import typing as typ

if typ.TYPE_CHECKING:
    import pathlib
    import subprocess


def unused_port() -> int:
    """Reserve an ephemeral loopback port for an independent server test.

    Returns
    -------
    int
        The kernel-selected port after releasing the short reservation.
    """
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return int(reservation.getsockname()[1])


def wait_for_journal(
    database: pathlib.Path,
    process: subprocess.Popen[str],
    query: str,
    *,
    timeout: float = 10,
) -> None:
    """Wait until ``query`` returns a non-zero count, or the child exits.

    Parameters
    ----------
    database : pathlib.Path
        SQLite journal the child process is writing.
    process : subprocess.Popen[str]
        The installed collector that must remain alive while waiting.
    query : str
        Fixed SQL selecting one integer count expected to become positive.
    timeout : float, default 10
        Seconds before the wait is treated as a failure.

    Raises
    ------
    AssertionError
        If the bounded wait expires before the query reports a row.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if database.exists():
            with (
                contextlib.suppress(sqlite3.Error),
                contextlib.closing(sqlite3.connect(database)) as connection,
            ):
                row = connection.execute(query).fetchone()
                if row is not None and row[0] >= 1:
                    return
        if process.poll() is not None:
            message = (
                "The installed collector exited with status "
                f"{process.returncode} before persisting an observed event."
            )
            raise AssertionError(message)
        time.sleep(0.05)
    message = (
        "The installed collector did not persist an observed event within "
        f"{timeout:g} seconds."
    )
    raise AssertionError(message)
