"""Read visible Lody history for one explicitly selected board revision."""

import asyncio
import collections
import time
import typing as typ

import falcon
import msgspec

from ishiban.cache_entries import fresh_cache_entry, remember_cache_entry
from ishiban.domain import StorageUnavailableError
from ishiban.inspector_api import requested_session_id
from ishiban.lody import ReadLimits, read_json_object
from ishiban.protocol import ProtocolError
from ishiban.session_registry import LEGACY_PROVIDER

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.session_registry import ExternalSessionRef
    from ishiban.storage import Store

_LIMIT = 250
_MAX_TEXT = 256 * 1024
_CAPACITY = 8
_RETENTION_SECONDS = 15
_DEADLINE_SECONDS = 30
type _HistoryKey = tuple[str, int]


class _Author(msgspec.Struct, rename="camel"):
    """Expose only the speaker and turn, omitting account and machine IDs."""

    name: str | None = None
    turn_id: str | None = None


class _Message(msgspec.Struct):
    """Accept visible messages, for example an assistant reply."""

    index: int
    id: str
    role: typ.Literal["user", "assistant", "system"]
    text: str
    timestamp: str | int | float | None = None
    author: _Author | None = None


class _History(msgspec.Struct, rename="camel"):
    """Decode the public session history response, excluding extra fields."""

    ok: bool
    workspace_id: str
    session_id: str
    total: int
    returned: int
    entries: list[_Message]


class _Cached(msgspec.Struct):
    """Keep a short-lived history bound to its source revision."""

    expires_at: float
    history: _History


def _validate(history: _History, workspace: str, session: str) -> None:
    """Reject a foreign response before checking its bounded entries.

    For example, ``_validate(history, "ws-1", "s-1")`` returns ``None`` when
    identity and entry bounds match, and raises ``ProtocolError`` otherwise.

    Raises
    ------
    ProtocolError
        For foreign identities, inconsistent counts or oversized entries.
    """
    actual = (history.ok, history.workspace_id, history.session_id)
    if actual != (True, workspace, session):
        message = "Foreign session history."
        raise ProtocolError(message)
    _validate_entries(history)


def _validate_entries(history: _History) -> None:
    """Check visible-message counts and text size before returning history.

    Raises
    ------
    ProtocolError
        When counts are inconsistent or a message exceeds the text bound.
    """
    count = len(history.entries)
    if count != history.returned or count > min(history.total, _LIMIT):
        message = "Inconsistent session history."
        raise ProtocolError(message)
    if any(len(entry.text.encode()) > _MAX_TEXT for entry in history.entries):
        message = "Oversized session message."
        raise ProtocolError(message)


def _history_target(
    owner: ExternalSessionRef | None, workspace_id: str, selector: str, session: str
) -> tuple[str, str, str]:
    """Resolve CLI external ID, expected workspace ID, and workspace selector.

    Returns
    -------
    tuple[str, str, str]
        ``(external_id, workspace_id, selector)`` for the CLI history read.

    Raises
    ------
    ProtocolError
        If the resolved external session ID is blank or option-like.
    """
    if owner is None:
        external_id, resolved_ws, resolved_selector = session, workspace_id, selector
    else:
        external_id = owner.external_id
        resolved_ws = owner.upstream_workspace
        resolved_selector = (
            selector
            if owner.provider_instance == LEGACY_PROVIDER
            else owner.upstream_workspace
        )
    if not external_id or external_id.strip() != external_id:
        message = "Invalid upstream session identity."
        raise ProtocolError(message)
    if external_id.startswith("-"):
        message = "Invalid upstream session identity."
        raise ProtocolError(message)
    return external_id, resolved_ws, resolved_selector


class SessionHistoryResource:
    """Keep the worker's history reads isolated from collector storage."""

    def __init__(self, store: Store, selector: str) -> None:
        """Share two child slots and a small in-memory cache per workspace."""
        self._store = store
        self._selector = selector
        self._slots = asyncio.Semaphore(2)
        self._recent: collections.OrderedDict[_HistoryKey, _Cached] = (
            collections.OrderedDict()
        )
        self._expiry_timers: dict[_HistoryKey, asyncio.TimerHandle] = {}
        self._active_loads: dict[_HistoryKey, object] = {}

    async def _check_revision(self, session: str, revision: int) -> None:
        """Require the exact board revision both before and after a slow read.

        Raises
        ------
        falcon.HTTPNotFound
            For absent or removed sessions.
        falcon.HTTPConflict
            If the observation has advanced.
        """
        row = await self._store.session_projection(session)
        if row is None or row.get("removed"):
            raise falcon.HTTPNotFound
        if row["lastEventId"] != revision:
            raise falcon.HTTPConflict

    async def _load(self, session: str) -> _History:
        """Read at most 250 visible messages, for example after selecting a child.

        Returns
        -------
        _History
            Validated messages in provider order.

        Raises
        ------
        falcon.HTTPServiceUnavailable
            If the bounded CLI read fails or returns invalid evidence.
        """
        try:
            owner = await self._store.registry.owner(session)
            external_id, workspace_id, selector = _history_target(
                owner, self._store.workspace_id, self._selector, session
            )
            raw = await read_json_object(
                (
                    "session",
                    "history",
                    external_id,
                    "--workspace",
                    selector,
                    "--limit",
                    str(_LIMIT),
                    "--json",
                ),
                limits=ReadLimits(
                    4 * 1024 * 1024, _DEADLINE_SECONDS, allow_transport_logs=True
                ),
            )
            history = msgspec.json.decode(raw, type=_History)
            _validate(history, workspace_id, external_id)
        except (
            OSError,
            TimeoutError,
            ProtocolError,
            msgspec.DecodeError,
            StorageUnavailableError,
        ) as exc:
            raise falcon.HTTPServiceUnavailable from exc
        return history

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Serve a selection such as sessionId=child at revision 42.

        Raises
        ------
        falcon.HTTPBadRequest
            When the identity cannot be passed literally to the CLI.
        falcon.HTTPConflict
            When the request refers to a different workspace.
        """
        resp.set_header("Cache-Control", "no-store")
        session = requested_session_id(req, None)
        if session.startswith("-") or session.strip() != session:
            raise falcon.HTTPBadRequest
        revision = req.get_param_as_int("revision", required=True, min_value=0)
        if req.get_param("workspaceId") != self._store.workspace_id:
            raise falcon.HTTPConflict
        history = await self.read(
            session, revision, refresh=req.get_param("refresh") == "1"
        )
        turn_ids = frozenset(
            entry.author.turn_id
            for entry in history.entries
            if entry.author is not None and entry.author.turn_id is not None
        )
        evidence, ambiguous_ids = await self._store.turn_evidence.read(
            session, revision, turn_ids
        )
        await self._check_revision(session, revision)
        resp.media = {
            "workspaceId": history.workspace_id,
            "sessionId": session,
            "revision": revision,
            "total": history.total,
            "entries": msgspec.to_builtins(history.entries),
            "turnEvidence": evidence,
            "ambiguousTurnIds": ambiguous_ids,
        }

    async def read(self, session: str, revision: int, *, refresh: bool) -> _History:
        """Bound concurrent reads, including a refresh of an existing selection.

        A single ``_DEADLINE_SECONDS`` budget covers semaphore queueing and the
        bounded CLI read so queued callers cannot outlive the per-read limit.

        Returns
        -------
        _History
            Visible messages for the verified board member.

        Raises
        ------
        falcon.HTTPServiceUnavailable
            If waiting for a slot or executing the read exceeds its deadline.
        """
        try:
            async with asyncio.timeout(_DEADLINE_SECONDS):
                async with self._slots:
                    await self._check_revision(session, revision)
                    return await self._read(session, revision, refresh=refresh)
        except TimeoutError as exc:
            raise falcon.HTTPServiceUnavailable from exc

    async def _read(self, session: str, revision: int, *, refresh: bool) -> _History:
        """Reuse only a matching revision, for example when reopening a child.

        Returns
        -------
        _History
            A current history frame scoped to this worker.
        """
        key = (session, revision)
        if refresh:
            self._recent.pop(key, None)
            self._cancel_expiry(key)
        cached = fresh_cache_entry(self._recent, key, now=time.monotonic())
        if cached and not refresh:
            return cached.history
        if key not in self._recent:
            self._cancel_expiry(key)
        ticket = object()
        self._active_loads[key] = ticket
        try:
            history = await self._load(session)
            await self._check_revision(session, revision)
        finally:
            is_current_load = self._active_loads.get(key) is ticket
            if is_current_load:
                del self._active_loads[key]
        if is_current_load:
            self._remember(key, history)
        return history

    def _remember(self, key: _HistoryKey, history: _History) -> None:
        """Keep one result until its deadline, cancelling displaced timers."""
        self._cancel_expiry(key)
        expires_at = time.monotonic() + _RETENTION_SECONDS
        remember_cache_entry(
            self._recent,
            key,
            _Cached(expires_at, history),
            capacity=_CAPACITY,
        )
        for removed_key in tuple(self._expiry_timers):
            if removed_key not in self._recent:
                self._cancel_expiry(removed_key)
        self._expiry_timers[key] = asyncio.get_running_loop().call_later(
            _RETENTION_SECONDS, self._expire, key, expires_at
        )

    def _cancel_expiry(self, key: _HistoryKey) -> None:
        """Discard an obsolete timer after refresh, expiry or LRU eviction."""
        timer = self._expiry_timers.pop(key, None)
        if timer is not None:
            timer.cancel()

    def _expire(self, key: _HistoryKey, expires_at: float) -> None:
        """Drop cached prose at its deadline without capturing it in the timer."""
        self._expiry_timers.pop(key, None)
        cached = self._recent.get(key)
        if cached is None or cached.expires_at != expires_at:
            return
        remaining = expires_at - time.monotonic()
        if remaining > 0:
            self._expiry_timers[key] = asyncio.get_running_loop().call_later(
                remaining, self._expire, key, expires_at
            )
            return
        del self._recent[key]
