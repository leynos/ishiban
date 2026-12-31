"""Read the kernel's byte counts for the TCP connections of one process tree.

Linux counts the payload of each connection and announces the final count when
it destroys the socket. ``ss`` reads the same ``sock_diag`` interface. Reading
it needs no privilege, and nothing runs inside the measured program.

``TcpCounters`` must exist before the program starts, so that no announcement
is missed. Call ``look`` often while it runs to learn which connections belong
to it, because an announcement names no process. Every method can block for a
few milliseconds. This module knows nothing about Lody; reuse it for any owned
child whose traffic matters.
"""

import contextlib
import ipaddress
import pathlib
import socket
import struct
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# Values from the kernel headers ``linux/netlink.h``, ``linux/sock_diag.h``,
# ``linux/inet_diag.h`` and ``linux/tcp.h``. They are a stable interface.
_NETLINK_SOCK_DIAG = 4
_DESTROYED_TCP4_AND_TCP6 = 0b101
_SOCK_DIAG_BY_FAMILY = 20
_NLMSG_ERROR = 2
_NLMSG_DONE = 3
_REQUEST_DUMP = 0x301
# Every state except TIME_WAIT and LISTEN, which belong to no transfer.
_CONNECTED_STATES = 0xFFF & ~(1 << 6) & ~(1 << 10)
_INET_DIAG_INFO = 2

_HEADER = struct.Struct("=IHHII")
_QUERY = struct.Struct("=BBBxI48x")
# Family, remote address and socket cookie of one ``inet_diag_msg``. A closed
# socket has no inode.
_SOCKET = struct.Struct("=B3x4x16x16s4xQ20x")
_INODE = struct.Struct("=68xI")
_ATTRIBUTE = struct.Struct("=HH")
_BYTES_RECEIVED = struct.Struct("=128xQ")

_RECEIVE_BYTES = 262_144
_EVENT_QUEUE_BYTES = 1_048_576
_DUMP_SECONDS = 1.0


class Connection(typ.NamedTuple):
    """One kernel record. The cookie identifies a socket until reboot."""

    cookie: int
    remote: ipaddress.IPv4Address | ipaddress.IPv6Address
    received: int


class Received(typ.NamedTuple):
    """Bytes received so far, and whether that is the whole amount.

    For example, ``Received(0, is_final=False)`` means that no connection was
    seen, which does not prove that there was none.
    """

    count: int
    is_final: bool


def _aligned(size: int) -> int:
    """Round up to the four-byte boundary that netlink uses.

    Returns
    -------
    int
        For example, 6 becomes 8.
    """
    return (size + 3) & ~3


def _received(attributes: bytes) -> int:
    """Find the received-byte counter among one record's attributes.

    Returns
    -------
    int
        Zero for a connection that has received nothing.

    Raises
    ------
    OSError
        If the kernel sent no counter, because that does not mean zero bytes.
    """
    offset = 0
    while offset + _ATTRIBUTE.size <= len(attributes):
        size, kind = _ATTRIBUTE.unpack_from(attributes, offset)
        start = offset + _ATTRIBUTE.size
        if kind == _INET_DIAG_INFO and size >= _ATTRIBUTE.size + _BYTES_RECEIVED.size:
            return _BYTES_RECEIVED.unpack_from(attributes, start)[0]
        offset += max(_aligned(size), _ATTRIBUTE.size)
    message = "The kernel's socket diagnostics lack a byte counter."
    raise OSError(message)


def _connection(record: bytes) -> Connection:
    """Decode one ``inet_diag_msg`` and its attributes.

    Returns
    -------
    Connection
        An IPv4 address carried by an IPv6 socket is reported as IPv4.
    """
    family, address, cookie = _SOCKET.unpack_from(record)
    if family == socket.AF_INET:
        remote = ipaddress.IPv4Address(address[:4])
    else:
        remote = ipaddress.IPv6Address(address)
        remote = remote.ipv4_mapped or remote
    return Connection(cookie, remote, _received(record[_SOCKET.size :]))


def _records(data: bytes) -> cabc.Iterator[tuple[int, bytes]]:
    """Split one netlink datagram into message types and bodies.

    Yields
    ------
    tuple
        The message type and the bytes after its header.
    """
    offset = 0
    while offset + _HEADER.size <= len(data):
        size, kind, *_ = _HEADER.unpack_from(data, offset)
        if size < _HEADER.size:
            return
        yield kind, data[offset + _HEADER.size : offset + size]
        offset += _aligned(size)


def _ended(announcement: bytes) -> cabc.Iterator[Connection]:
    """Decode the closed sockets in one announcement.

    Yields
    ------
    Connection
        Only records that carry a final count.
    """
    for kind, record in _records(announcement):
        if kind == _SOCK_DIAG_BY_FAMILY and len(record) >= _SOCKET.size:
            with contextlib.suppress(OSError):
                yield _connection(record)


def is_remote(connection: Connection) -> bool:
    """Leave out traffic that never crosses the network.

    Returns
    -------
    bool
        False for a loopback address, such as a local helper's.
    """
    return not connection.remote.is_loopback


def _tree(pid: int) -> cabc.Iterator[int]:
    """List a process and its living descendants.

    Yields
    ------
    int
        Process IDs. A process that ends meanwhile is left out.
    """
    yield pid
    for path in pathlib.Path(f"/proc/{pid}/task").glob("*/children"):
        with contextlib.suppress(OSError):
            for child in path.read_text(encoding="ascii").split():
                yield from _tree(int(child))


def _socket_inodes(pid: int) -> set[int]:
    """Find the sockets that a process tree holds open.

    Returns
    -------
    set[int]
        Inodes of every kind of socket, not only TCP.
    """
    inodes = set[int]()
    for member in _tree(pid):
        with contextlib.suppress(OSError):
            for entry in pathlib.Path(f"/proc/{member}/fd").iterdir():
                with contextlib.suppress(OSError):
                    target = str(entry.readlink())
                    if target.startswith("socket:["):
                        inodes.add(int(target[8:-1]))
    return inodes


class TcpCounters:
    """Follow one process tree's connections until the kernel closes them.

    Opening it raises ``OSError`` where the interface does not exist.
    """

    def __init__(self, counts: cabc.Callable[[Connection], bool] = is_remote) -> None:
        """Subscribe before the child starts.

        Raises
        ------
        OSError
            Where the kernel offers no socket diagnostics.
        """
        self._counts = counts
        self._open = dict[int, int]()
        self._closed = dict[int, int]()
        # Python offers this family only on Linux.
        family = getattr(socket, "AF_NETLINK", None)
        if family is None:
            message = "This system has no socket diagnostics."
            raise OSError(message)
        self._events = socket.socket(family, socket.SOCK_RAW, _NETLINK_SOCK_DIAG)
        try:
            self._events.setsockopt(
                socket.SOL_SOCKET, socket.SO_RCVBUF, _EVENT_QUEUE_BYTES
            )
            self._events.bind((0, _DESTROYED_TCP4_AND_TCP6))
            self._events.settimeout(0)
            self._queries = socket.socket(family, socket.SOCK_RAW, _NETLINK_SOCK_DIAG)
        except OSError:
            self._events.close()
            raise
        self._queries.settimeout(_DUMP_SECONDS)

    def close(self) -> None:
        """Release both kernel sockets."""
        self._events.close()
        self._queries.close()

    def look(self, pid: int) -> None:
        """Learn the tree's current connections, then record any that ended.

        An unusable reply raises ``OSError``. The caller must then treat the
        total as incomplete.
        """
        # Read the inodes first. A connection that opens later waits one look.
        inodes = _socket_inodes(pid)
        for family in (socket.AF_INET, socket.AF_INET6) if inodes else ():
            for connection in self._dump(family, inodes):
                if self._counts(connection):
                    self._open[connection.cookie] = connection.received
        self.drain()

    def drain(self) -> None:
        """Record the final counts that the kernel has announced so far.

        If the queue overflowed or a record has no count, the affected
        connections stay open here, so the total never claims to be final.
        """
        for announcement in self._announcements():
            for ended in _ended(announcement):
                if ended.cookie in self._open:
                    self._closed[ended.cookie] = ended.received

    @property
    def received(self) -> Received:
        """Add up every connection seen, preferring its final count."""
        total = sum((self._open | self._closed).values())
        is_final = bool(self._open) and self._open.keys() == self._closed.keys()
        return Received(total, is_final)

    @property
    def is_waiting(self) -> bool:
        """Whether a connection was seen that has not been announced closed."""
        return self._open.keys() != self._closed.keys()

    def _announcements(self) -> cabc.Iterator[bytes]:
        """Take what the kernel has queued, without waiting for more.

        Yields
        ------
        bytes
            One datagram of closed sockets, from every process.
        """
        with contextlib.suppress(OSError):
            while True:
                yield self._events.recv(_RECEIVE_BYTES)

    def _dump(self, family: int, inodes: set[int]) -> cabc.Iterator[Connection]:
        """Ask the kernel for the connections behind some inodes.

        The kernel lists the connections of every process, so decode only the
        ones that match.

        Yields
        ------
        Connection
            Connections of one address family.

        Raises
        ------
        OSError
            If the kernel refuses the query.
        """
        query = _QUERY.pack(
            family, socket.IPPROTO_TCP, 1 << (_INET_DIAG_INFO - 1), _CONNECTED_STATES
        )
        size = _HEADER.size + len(query)
        header = _HEADER.pack(size, _SOCK_DIAG_BY_FAMILY, _REQUEST_DUMP, 0, 0)
        self._queries.send(header + query)
        while True:
            for kind, record in _records(self._queries.recv(_RECEIVE_BYTES)):
                if kind == _NLMSG_DONE:
                    return
                if kind == _NLMSG_ERROR:
                    message = "The kernel refused a socket diagnostics query."
                    raise OSError(message)
                if _INODE.unpack_from(record)[0] in inodes:
                    yield _connection(record)
