"""Read legacy sidecar activity when prioritizing collector enrichment."""

import typing as typ

from ishiban.runtime_evidence import STALE_ACTIVE_STATES

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.storage import Store


async def sidecar_active_ids(
    store: Store, projections: cabc.Sequence[cabc.Mapping[str, object]]
) -> frozenset[str]:
    """Find unknown journal rows whose sidecar overlay still looks active.

    Returns
    -------
    frozenset[str]
        Session IDs that should be probed before other unknown rows.
    """
    unknown = [
        dict(item)
        for item in projections
        if item.get("state") == "unknown" and item.get("removed") is not True
    ]
    if not unknown:
        return frozenset()
    overlaid = await store.restore_activity(unknown)
    return frozenset(
        sid
        for item in overlaid
        if item.get("state") in STALE_ACTIVE_STATES
        and isinstance((sid := item.get("sessionId")), str)
    )
