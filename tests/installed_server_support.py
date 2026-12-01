"""Serve an installed Ishiban distribution and check its packaged assets.

These helpers continue ``tests/installed_artefact_support.py``: they start the
installed server in its own process group, wait for readiness, compare each
response byte for byte with the wheel archive, and require that serving makes
no Lody call.
"""

import contextlib
import dataclasses as dc
import json
import os
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs the installed server.
import time
import typing as typ
import urllib.error
import urllib.request

from distribution_support import unused_port

if typ.TYPE_CHECKING:
    import pathlib

from installed_artefact_support import (
    START_TIMEOUT,
    STOP_TIMEOUT,
    Distribution,
    require,
    sanitized_environment,
)


@dc.dataclass(frozen=True, slots=True)
class ServeRequest:
    """The isolated resources one installed-server test owns."""

    distribution: Distribution
    venv: pathlib.Path
    state: pathlib.Path
    directory: pathlib.Path
    fake_bin: pathlib.Path
    calls: pathlib.Path


def url(port: int, path: str) -> bytes:
    """Fetch one loopback response body with a bounded timeout.

    Returns
    -------
    bytes
        The response body.
    """
    with urllib.request.urlopen(
        f"http://127.0.0.1:{port}{path}", timeout=2
    ) as response:
        return response.read()


def wait_for_ready(
    port: int, process: subprocess.Popen[bytes], directory: pathlib.Path
) -> None:
    """Wait until the installed server answers its readiness probe.

    Raises
    ------
    AssertionError
        If the bounded wait expires before readiness.
    """
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        try:
            if url(port, "/ready") == b'{"status": "ok"}':
                return
        except urllib.error.URLError, ConnectionError, TimeoutError:
            pass
        if process.poll() is not None:
            break
        time.sleep(0.05)
    log = (directory / "serve.log").read_text(encoding="utf-8", errors="replace")
    message = f"The installed server must become ready: {log[-2000:]}"
    raise AssertionError(message)


def serve(request: ServeRequest) -> None:
    """Serve the packaged board and compare every asset with the wheel bytes."""
    environment = sanitized_environment(request.directory, request.fake_bin)
    port = unused_port()
    before = request.calls.read_text(encoding="utf-8")
    with (
        (request.directory / "serve.log").open("w", encoding="utf-8") as log,
        subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv, no shell.
            [
                str(request.venv / "bin" / "ishiban"),
                "serve",
                "--state-directory",
                str(request.state),
                "--port",
                str(port),
            ],
            cwd=request.directory / "elsewhere",
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as process,
    ):
        try:
            wait_for_ready(port, process, request.directory)
            require(
                condition=url(port, "/") == request.distribution.web["index.html"],
                message="The server must return the packaged entry document.",
            )
            for asset in ("app.js", "styles.css"):
                require(
                    condition=url(port, f"/{asset}") == request.distribution.web[asset],
                    message=f"The server must return {asset} byte for byte.",
                )
            snapshot = json.loads(url(port, "/api/v1/snapshot"))
            require(
                condition=snapshot["workspaceId"] == "workspace",
                message="The server must read the collector's saved workspace.",
            )
            os.killpg(process.pid, signal.SIGINT)
            require(
                condition=process.wait(timeout=STOP_TIMEOUT) == 0,
                message="The installed server must stop cleanly after SIGINT.",
            )
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
    require(
        condition=request.calls.read_text(encoding="utf-8") == before,
        message="Serving the board must not call Lody again.",
    )
