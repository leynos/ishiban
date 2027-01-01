"""Calibrate the egress probe against bytes that the test itself counts."""

import asyncio
import contextlib
import functools
import json
import pathlib
import shutil
import ssl
import subprocess  # ruff: ignore[suspicious-subprocess-import] - run the measuring script as an operator does.
import sys
import typing as typ

import pytest

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_TOOL = pathlib.Path(__file__).resolve().parents[1] / "tools/measure_lody_egress.py"
_SESSION = "session-that-must-stay-private"
_KEY = b"0123456789abcdef"
_BODY = b"x" * 200_000
_CLIENT = """#!/usr/bin/env node
import tls from 'node:tls';
const socket = tls.connect({
  host: '127.0.0.1', port: PORT, ciphers: 'PSK', maxVersion: 'TLSv1.2',
  pskCallback: () => ({psk: Buffer.from('KEY'), identity: 'lody'}),
  checkServerIdentity: () => undefined
}, () => socket.write('hello'));
socket.on('data', () => {});
socket.on('end', () => { if (!process.argv.includes('--follow')) process.exit(0); });
if (process.argv.includes('--follow')) setInterval(() => {}, 1000);
"""
_PRINTED = "output-that-must-stay-private"
_TALKATIVE = f"console.log('{_PRINTED}'); console.error('{_PRINTED}');"
_SLOW_TO_STOP = "process.on('SIGINT', () => setTimeout(() => process.exit(0), 1500));"
# A helper that Lody starts, using the positional forms of ``connect``.
_HELPED = """#!/usr/bin/env node
import {spawnSync} from 'node:child_process';
const code = `
const net = require('node:net');
// Never resolve or contact the provider's domain.
require('node:dns').lookup = (_host, options, done) =>
  done(null, options.all ? [{address: '127.0.0.1', family: 4}] : '127.0.0.1', 4);
net.connect(PORT, 'localhost').on('error', () => {}).end('hello');
new net.Socket().on('error', () => {}).connect(PORT, '127.0.0.1').end('hello');
net.connect('/nonexistent/socket').on('error', () => {});
new net.Socket().on('error', () => {}).connect(9, 'streams.invalid.loro.dev');
`;
spawnSync(process.execPath, ['-e', code]);
"""


class _Wire:
    """Relay to a TLS server and count what crosses the client's socket."""

    def __init__(self) -> None:
        """Start both counts at zero."""
        self.received = 0
        self.sent = 0

    async def relay(
        self,
        port: int,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Copy both directions until each side has finished."""
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", port)

        async def copy(
            source: asyncio.StreamReader, sink: asyncio.StreamWriter, field: str
        ) -> None:
            """Count each chunk before passing it on."""
            with contextlib.suppress(ConnectionError):
                while data := await source.read(65536):
                    setattr(self, field, getattr(self, field) + len(data))
                    sink.write(data)
                    await sink.drain()
                sink.write_eof()

        await asyncio.gather(
            copy(reader, up_writer, "sent"), copy(up_reader, writer, "received")
        )
        writer.close()
        up_writer.close()


async def _answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Send a known body to one client."""
    await reader.read(5)
    writer.write(_BODY)
    await writer.drain()
    writer.close()


@contextlib.asynccontextmanager
async def _counted_server() -> cabc.AsyncIterator[tuple[int, _Wire]]:
    """Serve TLS behind a relay that sees only encrypted bytes.

    Yields
    ------
    tuple
        The relay's port and its counts.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    context.set_ciphers("PSK")
    context.set_psk_server_callback(lambda _identity: _KEY)
    wire = _Wire()
    server = await asyncio.start_server(_answer, "127.0.0.1", 0, ssl=context)
    port = server.sockets[0].getsockname()[1]
    relay = await asyncio.start_server(
        lambda reader, writer: wire.relay(port, reader, writer), "127.0.0.1", 0
    )
    async with server, relay:
        yield relay.sockets[0].getsockname()[1], wire


def _measure(
    directory: pathlib.Path, port: int, *arguments: str, client: str = _CLIENT
) -> dict[str, typ.Any]:
    """Run the script against a fake CLI, which opens one TLS connection.

    Returns
    -------
    dict
        The printed report.
    """
    executable = directory / "bin" / "lody"
    executable.parent.mkdir()
    (executable.parent / "package.json").write_text('{"type":"module"}')
    executable.write_text(
        client.replace("PORT", str(port)).replace("KEY", _KEY.decode())
    )
    executable.chmod(0o700)
    command = (sys.executable, str(_TOOL), "--label", "fixture", "--seconds", "3")
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed test command.
        (*command, "--", str(executable), *arguments),
        capture_output=True,
        check=True,
        timeout=60,
    )
    printed = result.stdout + result.stderr
    assert _PRINTED.encode() not in printed, "Report no command output."
    assert _SESSION.encode() not in printed, "Report no arguments."
    assert str(port).encode() not in result.stdout, "Report no destinations."
    return json.loads(result.stdout)


@pytest.mark.asyncio
async def test_counts_match_the_wire(tmp_path: pathlib.Path) -> None:
    """The totals equal the encrypted bytes, not the decrypted body."""
    assert shutil.which("node"), "The Lody CLI and this probe need Node."
    async with _counted_server() as (port, wire):
        report = await asyncio.to_thread(
            functools.partial(_measure, client=_CLIENT + _TALKATIVE),
            tmp_path,
            port,
            "session",
            "history",
            _SESSION,
        )
    history = report["operations"].pop("session.history")
    assert not report["operations"], "Report only the command that ran."
    assert history["processes"] == 1, "Count its one process."
    ((kind, totals),) = history["traffic"].items()
    assert (kind, totals["connections"]) == ("loopback", 1), "Classify the server."
    assert (totals["received"], totals["sent"]) == (wire.received, wire.sent), (
        "Count what crossed the socket."
    )


@pytest.mark.asyncio
async def test_a_stopped_follower_keeps_its_counts(tmp_path: pathlib.Path) -> None:
    """Stopping an observer at the deadline does not lose its traffic."""
    async with _counted_server() as (port, wire):
        report = await asyncio.to_thread(
            functools.partial(_measure, client=_CLIENT + _SLOW_TO_STOP),
            tmp_path,
            port,
            "session",
            "observe",
            "--follow",
        )
    assert not report["endedByItself"], "The deadline stopped the follower."
    assert report["seconds"] >= 4.5, "Bytes count until it stops, so time it too."
    traffic = report["operations"]["session.follow"]["traffic"]["loopback"]
    assert traffic["received"] == wire.received, "Keep the last report."


@pytest.mark.asyncio
async def test_a_helper_counts_under_its_command(tmp_path: pathlib.Path) -> None:
    """A child process and each form of ``connect`` keep the right labels."""
    async with _counted_server() as (port, _wire):
        report = await asyncio.to_thread(
            _measure, tmp_path, port, "session", "status", client=_HELPED
        )
    status = report["operations"].pop("session.status")
    assert not report["operations"], "Name the helper after its command."
    assert status["processes"] == 2, "Count the command and its helper."
    connections = {
        kind: totals["connections"] for kind, totals in status["traffic"].items()
    }
    assert connections == {"local": 1, "loopback": 2, "streams": 1}, (
        "Classify positional hosts and paths."
    )


def test_an_unknown_program_is_refused(tmp_path: pathlib.Path) -> None:
    """The script starts only commands whose traffic it can explain."""
    trace = tmp_path / "started"
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed test command.
        (sys.executable, str(_TOOL), "--label", "x", "--", "touch", str(trace)),
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 2, "Reject the command."
    assert not trace.exists(), "Reject it before it starts."
