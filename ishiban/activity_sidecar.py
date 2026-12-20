"""Adapt the local activity sidecar for single and batch HTTP requests.

Only this binding maps stored markers into cache hits and applies a live
observation to the original metadata before the store checks its revision.
"""

import typing as typ

from ishiban.activity_resolution import ActivityResolver, StoredActivity
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.projections import apply_observation
from ishiban.storage.session_queries import (
    CapturedProjection,
    captured_projection,
    projection_row,
)

if typ.TYPE_CHECKING:
    from ishiban import session_reads
    from ishiban.activity_resolution import ActivityUpdate
    from ishiban.storage import Store


def _project(
    previous: CapturedProjection, update: ActivityUpdate
) -> CapturedProjection:
    """Encode retained catalogue facts alongside fresh turn evidence.

    Returns
    -------
    CapturedProjection
        For example, only the private marker records the observed generation.
    """
    row = apply_observation(
        projection_row(previous), update.observed, 0, update.observed_at
    )
    facts = update.facts
    row.update({
        "machineId": facts.machine_id,
        "title": facts.title,
        "archived": facts.archived,
        "removed": facts.removed,
        "lastEvidenceGeneration": facts.last_evidence_generation,
        "_sourceGeneration": update.generation,
        "activitySource": "lazy",
    })
    return captured_projection(row)


def activity_resolver(
    store: Store, reads: session_reads.SessionReads
) -> ActivityResolver[CapturedProjection]:
    """Bind the callbacks used by both HTTP resources in one workspace.

    Returns
    -------
    ActivityResolver
        For example, a batch can restore all candidates in one store call.
    """

    async def lookup(session_id: str) -> CapturedProjection | None:
        """Capture the current row for this activity request alone.

        Returns
        -------
        CapturedProjection or None
            For example, an absent session has no captured row.
        """
        row = await storage_call(store.session_projection(session_id))
        return captured_projection(row) if row is not None else None

    async def restore(
        projections: list[CapturedProjection],
    ) -> list[StoredActivity[CapturedProjection]]:
        """Translate the private cache marker into an explicit hit.

        Returns
        -------
        list[StoredActivity]
            For example, an untouched metadata row is a cache miss.
        """
        rows = [projection_row(view) for view in projections]
        views = await storage_call(store.restore_activity(rows))
        return [
            StoredActivity(
                captured_projection(view), cached=view.get("activitySource") == "lazy"
            )
            for view in views
        ]

    async def remember(view: CapturedProjection) -> CapturedProjection | None:
        """Save under the captured revision and decode the accepted view.

        Returns
        -------
        CapturedProjection or None
            For example, a rejected generation yields no projection.
        """
        saved = await storage_call(store.remember_activity(projection_row(view)))
        return captured_projection(saved) if saved is not None else None

    return ActivityResolver(
        workspace_id=reads.queries.workspace_id,
        projection=lookup,
        facts=lambda view: view.facts,
        restore=restore,
        observe=reads.activity_result,
        project=_project,
        remember=remember,
    )
