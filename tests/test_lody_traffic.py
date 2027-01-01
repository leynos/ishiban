"""Charge optional Lody work the bytes that it really received (#214)."""

import asyncio
import contextlib
import functools
import ipaddress
import os
import socket
import struct
import sys
import typing as typ
from unittest import mock

import msgspec
import pytest
from lody_process_support import create_fake_lody

from ishiban.lody import JsonReadOptions, read_json_value
from ishiban.lody_admission import ACTIVE, Admission
from ishiban.lody_allowance import COSTS, Allowance, Charge
from ishiban.lody_budget import Budget
from ishiban.lody_traffic import measured
from ishiban.tcp_counters import Connection, Received, TcpCounters, is_remote

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

_STATUS = COSTS["session.status"]
# The kernel also counts one byte for the end of a stream.
_PAYLOAD = b"x" * 2_999_500
_DOWNLOAD = """
import socket
with socket.create_connection(("127.0.0.1", PORT)) as link:
    while link.recv(65536):
        pass
    PAUSE
payload = '{"ok":true}'
"""
_HELPER = """
import subprocess
subprocess.run([sys.executable, "-c", {source!r}], check=True)
payload = '{{"ok":true}}'
"""
_needs_linux = pytest.mark.skipif(
    sys.platform != "linux", reason="Only Linux reports socket counters."
)


def _failing() -> TcpCounters:
    """Open normally, then refuse the first look, as a hardened kernel could.

    Returns
    -------
    TcpCounters
        A stand-in that never sees a connection.
    """
    return mock.Mock(
        spec=TcpCounters,
        look=mock.Mock(side_effect=PermissionError),
        received=Received(0, is_final=False),
        is_waiting=False,
    )


def _unavailable() -> TcpCounters:
    """Stand in for a system without socket diagnostics.

    Raises
    ------
    OSError
        Always.
    """
    raise OSError


# The test server is local, so count loopback connections too.
_count_local = functools.partial(TcpCounters, lambda _connection: True)


async def _serve(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Send the known payload and close."""
    writer.write(_PAYLOAD)
    await writer.drain()
    writer.close()


def _ending(seconds: float) -> contextlib.AbstractContextManager[object]:
    """Require a short deadline to pass, and a long one not to.

    Returns
    -------
    AbstractContextManager
        The expected end of a command with this deadline.
    """
    if seconds < 20:
        return pytest.raises(TimeoutError)
    return contextlib.nullcontext()


async def _charge(
    directory: pathlib.Path,
    source: str,
    counters: cabc.Callable[[], TcpCounters],
    *,
    seconds: float = 20,
) -> Charge:
    """Run one fake status check against a local server and read its charge.

    Returns
    -------
    Charge
        The only charge in the shared file.
    """
    server = await asyncio.start_server(_serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    executable, _ = create_fake_lody(directory, source.replace("PORT", str(port)))
    admission = Admission(
        directory / "budget", measure=functools.partial(measured, counters=counters)
    )
    command = (str(executable), "session", "status")
    async with server:
        # This process downloads as well. Only the child's bytes may count.
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        with ACTIVE.set(admission), _ending(seconds):
            await read_json_value(command, JsonReadOptions(deadline_seconds=seconds))
        await reader.read()
        writer.close()
    data = (admission.directory / "budget.json").read_bytes()
    (charge,) = msgspec.json.decode(data, type=Budget).allowance.charges
    return charge


def _download(pause: str = "") -> str:
    """Write a child that downloads the payload and answers.

    Returns
    -------
    str
        Source with only the port left to fill in.
    """
    return _DOWNLOAD.replace("PAUSE", pause or "pass")


@_needs_linux
@pytest.mark.parametrize("is_helper", [False, True])
@pytest.mark.asyncio
async def test_a_check_is_charged_what_it_received(
    tmp_path: pathlib.Path, *, is_helper: bool
) -> None:
    """Count the child and its helpers, but no other process."""
    source = _download("import time; time.sleep(0.5)")
    if is_helper:
        source = _HELPER.format(source=source)
    charge = await _charge(tmp_path, source, _count_local)
    assert charge.is_measured, "Every connection was seen to its end."
    assert charge.cost == 3000, "Charge the download, not the estimate."


@_needs_linux
@pytest.mark.asyncio
async def test_a_check_that_times_out_is_still_charged(tmp_path: pathlib.Path) -> None:
    """A large download that never answers must not look cheap."""
    source = _download("import time; time.sleep(30)")
    charge = await _charge(tmp_path, source, _count_local, seconds=3)
    assert (charge.cost, charge.is_measured) == (3000, True), "Charge the bytes."


@pytest.mark.parametrize("counters", [_unavailable, _failing, TcpCounters])
@pytest.mark.asyncio
async def test_a_check_without_a_measurement_keeps_its_estimate(
    tmp_path: pathlib.Path, counters: cabc.Callable[[], TcpCounters]
) -> None:
    """Neither a failure nor an unseen connection makes a check free.

    The ordinary counters ignore the local server, so they see no connection.
    """
    charge = await _charge(tmp_path, _download(), counters)
    assert (charge.cost, charge.is_measured) == (_STATUS, False), "Keep the estimate."


@pytest.mark.parametrize(
    ("received", "cost"),
    [
        (Received(20_525_011, is_final=True), 20_526),
        (Received(1, is_final=True), 1),
        (Received(1, is_final=False), _STATUS),
        (Received(7_000_000, is_final=False), 7000),
    ],
)
def test_a_measurement_corrects_only_its_own_charge(
    received: Received, cost: int
) -> None:
    """A late result cannot change a newer start, and a partial one only adds."""
    allowance = Allowance()
    allowance.admits("session.status", 0, token=1)
    allowance.admits("session.status", 10, token=2)
    allowance.correct(1, received, 20)
    newer, corrected = allowance.charges
    assert newer == Charge(10, _STATUS, 2), "Correct the first charge alone."
    assert corrected == Charge(20, cost, 1, is_measured=received.is_final), (
        "Say if it is whole."
    )


def test_a_huge_check_holds_back_the_next_one() -> None:
    """One large download uses the hour, although it was admitted cheaply."""
    allowance = Allowance()
    assert allowance.admits("session.observe", 0, token=1), "The estimate fits."
    allowance.correct(1, Received(20_525_011, is_final=True), 45)
    assert not allowance.admits("session.status", 60, token=2), "The hour is spent."
    assert allowance.opens_at() == 3645, "Count the hour from the last byte."


def test_a_file_from_an_earlier_version_still_loads() -> None:
    """Charges once held only a time and a cost."""
    allowance = msgspec.json.decode(b'{"charges":[[5.0,430]]}', type=Allowance)
    assert allowance.charges == [Charge(5.0, 430)], "Treat it as an estimate."


@pytest.mark.parametrize(
    ("address", "expected"),
    [("127.0.0.1", False), ("::1", False), ("192.0.2.1", True), ("2001:db8::1", True)],
)
def test_only_network_traffic_counts(address: str, *, expected: bool) -> None:
    """A local helper's traffic is not egress."""
    connection = Connection(1, ipaddress.ip_address(address), 0)
    assert is_remote(connection) == expected, "Judge by the remote address."


def _reply(kind: int, body: bytes) -> bytes:
    """Frame one kernel message, followed by the end of its dump.

    Returns
    -------
    bytes
        One netlink datagram.
    """
    header = struct.Struct("=IHHII")
    end = header.pack(header.size, 3, 0, 0, 0)
    return header.pack(header.size + len(body), kind, 0, 0, 0) + body + end


@_needs_linux
@pytest.mark.parametrize("fault", ["refused", "no counter"])
def test_an_unusable_reply_is_a_failure_not_zero_bytes(fault: str) -> None:
    """A final count of nothing would make a large download free."""
    near, far = socket.socketpair()
    if fault == "refused":
        reply = _reply(2, struct.pack("=i", -1))
    else:
        inode = os.fstat(near.fileno()).st_ino
        reply = _reply(20, struct.pack("=B3x4x16x16s4xQ16xI", 2, b"\xc0", 7, inode))
    kernel = mock.Mock(recv=mock.Mock(return_value=reply))
    with near, far, mock.patch("ishiban.tcp_counters.socket.socket") as opened:
        opened.return_value = kernel
        counters = TcpCounters()
        with pytest.raises(OSError, match="socket diagnostics"):
            counters.look(os.getpid())
    assert not counters.received.is_final, "Keep the estimate."
