"""Resolve present catalogue sessions into deterministic multi-session families.

``ishiban.enrichment_candidates`` consumes these groups to decide which members
need a family-recency probe. Inputs are domain-shaped ``CatalogueFacts`` values
translated by the collector adapter, so this module never reads Lody wire
records. Resolution follows present ``parentSessionId`` links, breaks parent
cycles at the lowest encountered session ID and excludes singleton families;
the policy matches ``groupSessions`` in ``src/session-families.ts``.
"""

import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import CatalogueFacts

MIN_MULTI_SESSION_FAMILY_SIZE = 2


def resolve_parent_root(
    session_id: str,
    parents: cabc.Mapping[str, str | None],
    resolved: dict[str, str],
) -> str:
    """Follow present ``parentSessionId`` links deterministically, breaking cycles.

    Returns
    -------
    str
        Canonical family root session identifier matching ``src/session-families.ts``.
    """
    path: list[str] = []
    indices: dict[str, int] = {}
    current = session_id
    while True:
        if current in resolved:
            root_id = resolved[current]
            break
        if current in indices:
            root_id = min(path[indices[current] :])
            break
        indices[current] = len(path)
        path.append(current)
        parent = parents[current]
        if parent is None or parent not in parents:
            root_id = current
            break
        current = parent
    for member_id in path:
        resolved[member_id] = root_id
    return root_id


def resolve_multi_session_families(
    sessions: cabc.Sequence[CatalogueFacts],
) -> dict[str, tuple[CatalogueFacts, ...]]:
    """Group catalogue rows into families with at least two present members.

    Returns
    -------
    dict[str, tuple[CatalogueFacts, ...]]
        Mapping from canonical root session ID to sorted family members.
    """
    ordered = sorted(sessions, key=lambda row: row.session_id)
    parents = {row.session_id: row.parent_session_id for row in ordered}
    resolved: dict[str, str] = {}
    groups: dict[str, list[CatalogueFacts]] = {}
    for row in ordered:
        root_id = resolve_parent_root(row.session_id, parents, resolved)
        groups.setdefault(root_id, []).append(row)
    return {
        root_id: tuple(members)
        for root_id, members in groups.items()
        if len(members) >= MIN_MULTI_SESSION_FAMILY_SIZE
    }
