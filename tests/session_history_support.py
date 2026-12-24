"""Bind scripted visible history to the original or a peer provider."""

import time
import typing as typ

import msgspec
import storage_support
from batch_activity_support import seed_unknown_sessions

from ishiban.history_facts import HistoryMessage, SessionHistory
from ishiban.lody_history import LodyHistoryReader
from ishiban.session_history import SessionHistoryReader
from ishiban.session_read_results import ReadEvents
from ishiban.session_reads import ReadCapabilities, SessionReads
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.session_queries import session_queries

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from falcon import testing

    from ishiban.storage import Store

type HistoryCallback = cabc.Callable[[str, int], cabc.Awaitable[SessionHistory | None]]


def visible_history(session_id: str, *texts: str) -> SessionHistory:
    """Build one bounded reply for an upstream session.

    Returns
    -------
    SessionHistory
        Assistant messages whose IDs match their text.
    """
    entries = tuple(
        HistoryMessage(index, text, "assistant", text)
        for index, text in enumerate(texts)
    )
    return SessionHistory(session_id, len(entries), entries)


async def child_reads(
    store: Store,
    history: HistoryCallback | None = None,
    *,
    events: ReadEvents | None = None,
) -> tuple[SessionReads, int]:
    """Seed one session of the original provider and route its reads.

    Returns
    -------
    tuple[SessionReads, int]
        The owner reads and the child's current journal revision.
    """
    await seed_unknown_sessions(store, ["child"])
    ports = ReadCapabilities(history=history or LodyHistoryReader("w1", "w1").read)
    reads = SessionReads(
        session_queries(store),
        {(LEGACY_PROVIDER, "w1"): ports},
        events=events or ReadEvents(),
    )
    return reads, await revision_of(store, "child")


async def child_reader(
    store: Store,
    history: HistoryCallback | None = None,
    *,
    events: ReadEvents | None = None,
    clock: cabc.Callable[[], float] = time.monotonic,
) -> tuple[SessionHistoryReader, int]:
    """Build a history reader over the seeded child of ``child_reads``.

    Returns
    -------
    tuple[SessionHistoryReader, int]
        The reader and the child's current journal revision.
    """
    reads, revision = await child_reads(store, history, events=events)
    return SessionHistoryReader(reads, clock=clock), revision


async def revision_of(store: Store, session_id: str) -> int:
    """Read the revision that a browser would send for one session.

    Returns
    -------
    int
        The current journal cursor of the session's projection.

    Raises
    ------
    LookupError
        If the session has no projection.
    """
    row = await session_queries(store).projection(session_id)
    if row is None:
        raise LookupError(session_id)
    return row.event_revision


async def current_generation(store: Store, session_id: str) -> int:
    """Read the open connection, so new evidence can arrive without a reconnect.

    Returns
    -------
    int
        The generation of the session's registered owner.

    Raises
    ------
    LookupError
        If the session has no connected owner.
    """
    queries = session_queries(store)
    owner = await queries.owner(session_id)
    generation = None if owner is None else await queries.generation(owner)
    if generation is None:
        raise LookupError(session_id)
    return generation


async def observe_newer(store: Store, session_id: str) -> None:
    """Commit newer evidence, so the selected board revision is superseded."""
    newer = storage_support.observed_session(state="running")
    event = storage_support.envelope(
        2,
        options=storage_support.EventOptions(
            stream_id="batch-test",
            session=msgspec.structs.replace(newer, session_id=session_id),
        ),
    )
    await store.ingest(
        msgspec.structs.replace(event, session_id=session_id),
        await current_generation(store, session_id),
    )


async def request_history(
    client: testing.ASGIConductor, store: Store, session_id: str
) -> testing.Result:
    """Request the current revision through the production route.

    Returns
    -------
    testing.Result
        The response for this workspace and public session.
    """
    return await client.simulate_get(
        "/api/v1/studio/history",
        params={
            "workspaceId": store.workspace_id,
            "sessionId": session_id,
            "revision": str(await revision_of(store, session_id)),
        },
    )
