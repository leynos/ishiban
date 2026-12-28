"""Describe the local evidence an owner-scoped read may consult.

SessionQueries supplies typed projections with explicit execution and message
revisions. Readers consume these facts without unpacking storage snapshots.
Collector composition supplies PublishNative separately to the command that
commits a verified peer status.
Both are implemented in storage.session_queries or by in-memory test doubles.
"""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import domain, session_registry

COLLECTOR_LODY_CONCURRENCY = 4


type PublishNative = cabc.Callable[
    [session_registry.ExternalSessionRef, domain.NativeUpdate, int],
    cabc.Awaitable[domain.NativeCommit | None],
]


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SessionQueries:
    """Read ownership and evidence without exposing the journal or sidecar."""

    workspace_id: str
    owner: cabc.Callable[
        [str], cabc.Awaitable[session_registry.ExternalSessionRef | None]
    ]
    generation: cabc.Callable[
        [session_registry.ExternalSessionRef], cabc.Awaitable[int | None]
    ]
    projection: cabc.Callable[[str], cabc.Awaitable[domain.SessionProjection | None]]
    sweep_entries: cabc.Callable[
        [frozenset[tuple[str, str]]], cabc.Awaitable[list[domain.CatalogueEntry]]
    ]
