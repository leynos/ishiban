"""Read legacy sidecar activity when prioritizing collector enrichment.

The activity sidecar persists on-demand runtime observations written by the
older observation path without appending journal events. Candidate selection
reads it only as a prioritization hint: unknown projections whose overlaid
sidecar state still looks active are probed before other unknown rows.
``ishiban.enrichment_selection`` calls ``sidecar_active_ids``; this module
delegates to ``Store.restore_activity`` and never writes sidecar facts.
"""

import typing as typ

from ishiban.runtime_evidence import STALE_ACTIVE_STATES
from ishiban.storage.collector_boundary import storage_call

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
    overlaid = await storage_call(store.restore_activity(unknown))
    return frozenset(
        sid
        for item in overlaid
        if item.get("state") in STALE_ACTIVE_STATES
        and isinstance((sid := item.get("sessionId")), str)
    )
