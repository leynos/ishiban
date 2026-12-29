"""Transport-neutral use cases shared by session inspection adapters.

These helpers accept the existing owner-routed session ports and return plain
application values. HTTP and MCP adapters remain responsible for their own
wire framing and error representation.
"""

import typing as typ

import msgspec

from ishiban import diagnostics
from ishiban.activity_resolution import MissingSessionError
from ishiban.collector_defaults import SharedDefaultsStatus
from ishiban.domain import PullRequest, StorageUnavailableError
from ishiban.public_projection import public_session
from ishiban.session_read_diagnostics import batch_projection_failure
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.session_queries import projection_row
from ishiban.turn_fields import encode_turn_fields

if typ.TYPE_CHECKING:
    from ishiban.activity_resolution import ActivityResolver
    from ishiban.domain import SessionShowMetadata
    from ishiban.pull_request_details import PullRequestTitles
    from ishiban.session_conversations import Conversation
    from ishiban.session_reads import SessionReads
    from ishiban.storage import Store
    from ishiban.storage.session_queries import CapturedProjection

LOGGER = diagnostics.get_logger(__name__)
MAX_ACTIVITY_FRAME_BYTES = 1_048_576


async def resolve_activity_member(
    resolver: ActivityResolver[CapturedProjection], session_id: str
) -> tuple[str, CapturedProjection | None]:
    """Resolve one batch member without letting its failure erase siblings.

    Returns
    -------
    tuple[str, CapturedProjection or None]
        The requested public identity and its optional resolved projection.
    """
    try:
        outcome = await resolver.resolve_and_remember_activity(session_id)
    except MissingSessionError:
        return session_id, None
    except StorageUnavailableError as error:
        batch_projection_failure(resolver.workspace_id, session_id, error)
        return session_id, None
    return session_id, outcome.projection


def activity_frame(
    workspace_id: str,
    session_id: str,
    projection: CapturedProjection | None,
) -> dict[str, object]:
    """Build one bounded public activity frame or its oversize marker.

    Returns
    -------
    dict[str, object]
        The ordinary scoped session or a small ``response_too_large`` marker.
    """
    frame = {
        "workspaceId": workspace_id,
        "sessionId": session_id,
        "session": (
            public_session(projection_row(projection))
            if projection is not None
            else None
        ),
    }
    if len(msgspec.json.encode(frame) + b"\n") <= MAX_ACTIVITY_FRAME_BYTES:
        return frame
    return {
        "workspaceId": workspace_id,
        "sessionId": session_id,
        "outcome": "response_too_large",
    }


async def resolve_recency(reads: SessionReads, session_id: str) -> dict[str, object]:
    """Read one session's history timestamp through its recorded owner.

    Returns
    -------
    dict[str, object]
        A scoped available or unavailable result that retains the execution
        watermark. No conversation text is read.
    """
    workspace_id = reads.queries.workspace_id
    basis = 0
    projection = await storage_call(reads.queries.projection(session_id))
    if projection is None:
        return _recency_frame(workspace_id, session_id, basis, None)
    result = await storage_call(
        reads.lookup(session_id, projection, lambda ports: ports.recency, show=True)
    )
    basis = result.basis
    return _recency_frame(workspace_id, session_id, basis, result.value)


def _recency_frame(
    workspace_id: str,
    session_id: str,
    basis: int,
    metadata: SessionShowMetadata | None,
) -> dict[str, object]:
    """Build one public recency outcome while retaining its read basis.

    Returns
    -------
    dict[str, object]
        Workspace and session scope, outcome, and optional history timestamp.
    """
    frame: dict[str, object] = {
        "workspaceId": workspace_id,
        "sessionId": session_id,
        "lastActivityEventId": basis,
        "outcome": "available" if metadata is not None else "unavailable",
    }
    if metadata is not None:
        frame["latestHistoryAt"] = metadata.latest_history_at
    return frame


def pull_request_urls(projection: dict[str, object]) -> list[str]:
    """Decode only the bounded catalogue URLs used by title readers.

    Returns
    -------
    list[str]
        Associated pull-request URLs in catalogue order.
    """
    prs = msgspec.convert(projection.get("pullRequests", []), type=list[PullRequest])
    return [pr.url for pr in prs]


async def seed_title_defaults(
    store: Store, reader: PullRequestTitles
) -> SharedDefaultsStatus:
    """Seed the reader's read-through memo from the shared cache.

    Returns
    -------
    SharedDefaultsStatus
        ``storage`` when the shared store could not be read, else ``ok``.
    """
    try:
        reader.seed_defaults(await storage_call(store.repository_defaults()))
    except StorageUnavailableError:
        LOGGER.warning("PR target defaults unavailable category=storage")
        return SharedDefaultsStatus.STORAGE
    return SharedDefaultsStatus.OK


async def refresh_titles(
    store: Store, reader: PullRequestTitles, urls: list[str]
) -> dict[str, object]:
    """Refresh the shared memo for an already validated selection.

    For example, a failed seed still permits a bounded title lookup.

    Returns
    -------
    dict
        Partial-result flag, lookup failure and shared cache outcome.
    """
    defaults = await seed_title_defaults(store, reader)
    reader.record_uses(urls)
    refresh = await reader.refresh(urls)
    return {
        "isPartial": refresh.is_partial,
        "failure": refresh.failure,
        "defaults": defaults.value,
    }


def history_frame(
    workspace_id: str,
    revision: int,
    conversation: Conversation,
    *,
    search: str | None = None,
) -> dict[str, object]:
    """Present visible entries and verified turn evidence for one selection.

    An explicit search, including an empty string, requests match counts.

    Returns
    -------
    dict
        The bounded viewer response with literal case-insensitive filtering.
    """
    history = conversation.history
    needle = (search or "").lower()
    entries = [entry for entry in history.entries if needle in entry.text.lower()]
    return {
        "workspaceId": workspace_id,
        "sessionId": history.session_id,
        "revision": revision,
        "total": history.total,
        "hasMore": history.has_more,
        "entries": msgspec.to_builtins(entries),
        "turnEvidence": {
            turn_id: encode_turn_fields(turn, include_empty_error=True)
            for turn_id, turn in conversation.evidence.facts.items()
        },
        "undecoratedTurnIds": conversation.evidence.undecorated,
        **(
            {"matches": len(entries), "loaded": len(history.entries)}
            if search is not None
            else {}
        ),
    }
