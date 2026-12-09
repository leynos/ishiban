"""Bounded read-only CLI processes for observation and PR enrichment.

For example, ``read_catalogue('leynos')`` terminates the list subprocess after
one complete validated response instead of waiting for transport teardown.
"""

import asyncio
import re
import typing as typ

from ishiban.catalogue_framing import CatalogueFramer
from ishiban.github_pr import (
    PR_URL,
    DefaultBranchCache,
    GitHubDefaultBranchRef,
    GitHubError,
    GitHubPR,
    GitHubRepository,
    GitHubResult,
    GitHubStackFacts,
    _PullRequestLookup,
    pr_repository,
    read_pull_requests,
)
from ishiban.lody_process_cleanup import _OwnedChild, child
from ishiban.protocol import Catalogue, ProtocolError, decode_catalogue

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = [
    "PR_URL",
    "DefaultBranchCache",
    "GitHubDefaultBranchRef",
    "GitHubError",
    "GitHubPR",
    "GitHubRepository",
    "GitHubResult",
    "GitHubStackFacts",
    "_OwnedChild",
    "_PullRequestLookup",
    "child",
    "pr_repository",
    "read_catalogue",
    "read_json_object",
    "read_pull_requests",
]

MAX_CATALOGUE_BYTES = 32 * 1024 * 1024

TRANSPORT_LINE = re.compile(
    rb"\[[A-Za-z0-9_-]+\] Remote Streams transport (?:attached|detached)"
)


def _json_after_transport(buffer: bytearray) -> bytes | None:
    """Skip only Lody's known transport prelude.

    For example, configuration reads need not retain transport log text.

    Returns
    -------
    bytes or None
        The JSON start, or None while a prelude line is incomplete.

    Raises
    ------
    ProtocolError
        If a complete non-JSON line is not recognized transport chatter.
    """
    while buffer:
        data = bytes(buffer).lstrip()
        if data.startswith(b"{"):
            return data
        line, separator, rest = data.partition(b"\n")
        if not separator:
            return None
        if line and TRANSPORT_LINE.fullmatch(line.rstrip(b"\r")) is None:
            message = "Unexpected CLI output before JSON."
            raise ProtocolError(message)
        buffer[:] = rest
    return None


async def read_json_object(
    command: tuple[str, ...],
    *,
    max_bytes: int = 1_048_576,
    deadline_seconds: float = 20,
    allow_transport_logs: bool = False,
) -> bytes:
    """Read one bounded CLI JSON object before transport EOF.

    For example, configuration reads may opt into known Lody transport chatter.

    Returns
    -------
    bytes
        The object, ready for the caller's typed decoder.

    Raises
    ------
    ProtocolError
        If stdout is unavailable, too large, or incomplete.
    """
    async with asyncio.timeout(deadline_seconds), child(command) as process:
        if process.stdin is not None:
            process.stdin.close()
        if process.stdout is None:
            message = "CLI stdout is unavailable."
            raise ProtocolError(message)
        data = bytearray()
        framer = CatalogueFramer()
        async for chunk in _bounded_json_chunks(
            process.stdout, max_bytes, allow_transport_logs=allow_transport_logs
        ):
            data.extend(chunk)
            if framer.feed(chunk):
                end = framer.consumed_bytes if allow_transport_logs else len(data)
                return bytes(data[:end])
    message = "CLI ended without a complete JSON object."
    raise ProtocolError(message)


async def _bounded_json_chunks(
    stdout: asyncio.StreamReader, max_bytes: int, *, allow_transport_logs: bool
) -> cabc.AsyncIterator[bytes]:
    """Remove known Lody chatter from bounded transport before JSON framing.

    For example, an incomplete transport line waits for the next pipe chunk.

    Yields
    ------
    bytes
        Transport chunks beginning at the JSON object.
    """
    prelude = bytearray()
    async for chunk in _bounded_chunks(stdout, max_bytes):
        if not allow_transport_logs:
            yield chunk
            continue
        prelude.extend(chunk)
        candidate = _json_after_transport(prelude)
        if candidate is None:
            continue
        allow_transport_logs = False
        yield candidate


async def _bounded_chunks(
    stdout: asyncio.StreamReader, max_bytes: int
) -> cabc.AsyncIterator[bytes]:
    """Count raw pipe bytes before parsing; for example, chatter uses the bound.

    Yields
    ------
    bytes
        Raw chunks while the configured bound is respected.

    Raises
    ------
    ProtocolError
        If the subprocess emits more than the allowed raw bytes.
    """
    received = 0
    while chunk := await stdout.read(65_536):
        received += len(chunk)
        if received > max_bytes:
            message = "CLI response exceeds its safety bound."
            raise ProtocolError(message)
        yield chunk


async def read_catalogue(workspace: str, executable: str = "lody") -> Catalogue:
    """Return one complete catalogue response with a sixty-second bound.

    For example, a successful empty list remains a valid catalogue, not a
    deletion instruction for previously journalled sessions.

    Returns
    -------
    Catalogue
        A complete, successful workspace catalogue.

    """
    command = (
        executable,
        "session",
        "list",
        "--workspace",
        workspace,
        "--all",
        "--json",
    )
    data = await read_json_object(
        command, max_bytes=MAX_CATALOGUE_BYTES, deadline_seconds=60
    )
    return decode_catalogue(data)
