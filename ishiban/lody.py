"""Bounded read-only CLI processes for observation and PR enrichment.

For example, ``read_catalogue('leynos')`` terminates the list subprocess after
one complete validated response instead of waiting for transport teardown.

Cuprum owns process creation, teardown and live streams here. This module keeps
the typed Lody reads: the fixed argument vectors, the output caps and the
protocol decoding.
"""

from ishiban.commands import (
    command_scope,
    json_after_transport,
    lody_command,
    read_json_object,
)
from ishiban.protocol import Catalogue, decode_catalogue

__all__ = [
    "MAX_CATALOGUE_BYTES",
    "command_scope",
    "json_after_transport",
    "read_catalogue",
    "read_json_object",
]

MAX_CATALOGUE_BYTES = 32 * 1024 * 1024


async def read_catalogue(workspace: str, executable: str = "lody") -> Catalogue:
    """Return one complete catalogue response with a sixty-second bound.

    For example, a successful empty list remains a valid catalogue, not a
    deletion instruction for previously journalled sessions.

    Returns
    -------
    Catalogue
        A complete, successful workspace catalogue.
    """
    command = lody_command(
        "session",
        "list",
        "--workspace",
        workspace,
        "--all",
        "--json",
    )
    data = await read_json_object(
        command,
        max_bytes=MAX_CATALOGUE_BYTES,
        deadline_seconds=60,
        lody_executable=executable,
    )
    return decode_catalogue(data)
