"""Share bounded, verified Lody session-show metadata across lazy readers."""

import asyncio
import dataclasses
import datetime as dt
import logging
import re
import time
import typing as typ

import msgspec

from ishiban.cached_lody_reads import CachedLodyReads, CachedReadPolicy
from ishiban.commands import lody_command, read_json_object
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import cuprum

MAX_SHOW_BYTES = 1_048_576

LOGGER = logging.getLogger(__name__)
MAX_CACHE_ENTRIES = 256
MAX_IN_FLIGHT_READS = 32
MAX_CONCURRENT_SHOWS = 2
SUCCESS_CACHE_SECONDS = 300.0
FAILURE_CACHE_SECONDS = 30.0
SESSION_TIMEOUT_SECONDS = 20.0
MAX_SHOW_LIFETIME_SECONDS = 45.0
MAX_TIMESTAMP_CHARS = 64
ISO_TIMESTAMP = re.compile(
    r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})\Z"
)


@dataclasses.dataclass(frozen=True, slots=True)
class SessionShowMetadata:
    """Retain verified recency and labels without private session payloads."""

    session_id: str
    agent_type: str | None
    agent_config_id: str | None
    latest_history_at: str | None


class _Workspace(msgspec.Struct):
    """Decode the workspace identity returned by session show."""

    id: str


class _Session(msgspec.Struct, rename="camel"):
    """Decode only identity and public agent fields from session show."""

    id: str
    agent_type: str | None = None
    agent_config_id: str | None = None


class _SessionShowResponse(msgspec.Struct, rename="camel"):
    """Decode the bounded session-show envelope and outer history time."""

    ok: bool
    workspace: _Workspace
    session: _Session
    latest_history_at: str | None


def _monotonic_time() -> float:
    """Return seconds for TTL expiry without changing the event-loop clock.

    Returns
    -------
    float
        The current monotonic time.
    """
    return time.monotonic()


async def read_show[T](
    command: cuprum.SafeCmd,
    response_type: type[T],
    deadline_seconds: float,
    *,
    lody_executable: str,
    allow_transport_logs: bool = False,
) -> T:
    """Decode one bounded CLI show envelope for caller identity checks.

    For example, configuration reads may permit Lody's known transport logs.

    Parameters
    ----------
    command : cuprum.SafeCmd
        The catalogued, exact argument vector for one read-only show command.
    response_type : type
        Typed envelope used to decode the returned JSON object.
    deadline_seconds : float
        Maximum process lifetime in seconds, including bounded output reads.
    lody_executable : str
        The executable the catalogued ``lody`` program binds to.
    allow_transport_logs : bool, default False
        Whether to accept known Lody transport-log lines around the JSON.

    Returns
    -------
    T
        A typed envelope whose identity the caller must still validate.
    """
    data = await read_json_object(
        command,
        max_bytes=MAX_SHOW_BYTES,
        deadline_seconds=deadline_seconds,
        lody_executable=lody_executable,
        allow_transport_logs=allow_transport_logs,
    )
    return msgspec.json.decode(data, type=response_type)


def _valid_history_time(value: str | None) -> str | None:
    """Retain an aware ISO timestamp only; an invalid value is unavailable.

    Returns
    -------
    str or None
        The original safe timestamp or no usable history time.
    """
    if value is None or len(value) > MAX_TIMESTAMP_CHARS:
        return None
    if ISO_TIMESTAMP.fullmatch(value) is None:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return value if parsed.tzinfo is not None else None


class SessionShowReader:
    """Own two shared metadata children and revision-keyed TTL results.

    For example, inspector and family recency reads for one unchanged tab
    share a single Lody command, while a newer execution watermark rereads it.
    """

    def __init__(
        self, workspace_id: str, selector: str, executable: str = "lody"
    ) -> None:
        """Bind command execution and response identities to one workspace."""
        self._workspace_id = workspace_id
        self._selector = selector
        self._executable = executable
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_SHOWS)
        self._reads = CachedLodyReads[tuple[str, int], SessionShowMetadata](
            CachedReadPolicy(
                capacity=MAX_CACHE_ENTRIES,
                max_inflight=MAX_IN_FLIGHT_READS,
                success_seconds=SUCCESS_CACHE_SECONDS,
                failure_seconds=FAILURE_CACHE_SECONDS,
            ),
            _monotonic_time,
            self._load,
        )

    async def read(self, session_id: str, basis: int = 0) -> SessionShowMetadata | None:
        """Return one verified result, sharing work at an execution watermark.

        For example, ``read("child", 40)`` reuses a cached result until the
        child reaches a newer activity event or its TTL expires.

        Returns
        -------
        SessionShowMetadata or None
            Verified safe fields, or an unavailable result.
        """
        return await self._reads.read((session_id, basis))

    async def close(self) -> None:
        """Cancel and reap owned show children when the API worker stops."""
        await self._reads.close()

    async def _load(self, key: tuple[str, int]) -> SessionShowMetadata | None:
        """Include semaphore wait and CLI execution in one total deadline.

        Returns
        -------
        SessionShowMetadata or None
            Verified show metadata or an unavailable result.
        """
        session_id, _basis = key
        async with asyncio.timeout(MAX_SHOW_LIFETIME_SECONDS):
            async with self._semaphore:
                return await self._read_session(session_id)

    async def _read_session(self, session_id: str) -> SessionShowMetadata | None:
        """Verify Lody's workspace and session before retaining public fields.

        Returns
        -------
        SessionShowMetadata or None
            Safe metadata for the requested identity only.

        Raises
        ------
        ProtocolError
            If Lody supplies a foreign identity or malformed history timestamp.
        """
        command = lody_command(
            "session",
            "show",
            "--workspace",
            self._selector,
            "--json",
            "--",
            session_id,
        )
        response = await read_show(
            command,
            _SessionShowResponse,
            SESSION_TIMEOUT_SECONDS,
            lody_executable=self._executable,
        )
        if response.ok is not True:
            LOGGER.warning("Lody metadata unavailable category=negative")
            return None
        if (
            response.workspace.id != self._workspace_id
            or response.session.id != session_id
        ):
            message = "Session show response identity mismatch."
            raise ProtocolError(message)
        history_time = _valid_history_time(response.latest_history_at)
        if response.latest_history_at is not None and history_time is None:
            message = "Session history time is not an aware ISO timestamp."
            raise ProtocolError(message)
        return SessionShowMetadata(
            session_id=session_id,
            agent_type=response.session.agent_type,
            agent_config_id=response.session.agent_config_id,
            latest_history_at=history_time,
        )
