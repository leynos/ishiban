"""Adapt the local activity sidecar for single and batch HTTP requests.

Only this binding maps stored markers into cache hits and applies a live
observation to the original metadata before the store checks its revision.
"""

import typing as typ

from ishiban.activity_resolution import ActivityResolver, StoredActivity
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.projections import apply_observation

if typ.TYPE_CHECKING:
    from ishiban import domain, session_reads
    from ishiban.activity_resolution import Projection
    from ishiban.storage import Store


def _project(
    previous: Projection,
    observed: domain.ObservedSession,
    generation: int | None,
    observed_at: int,
) -> Projection:
    """Build a lazy sidecar view while retaining the journal's metadata.

    Returns
    -------
    Projection
        For example, a live result cannot replace a title from the catalogue.
    """
    projection = apply_observation(previous, observed, 0, observed_at)
    for key in (
        "machineId",
        "title",
        "archived",
        "removed",
        "lastEvidenceGeneration",
    ):
        projection[key] = previous.get(key)
    projection["_sourceGeneration"] = generation
    projection["activitySource"] = "lazy"
    return projection


def activity_resolver(
    store: Store, reads: session_reads.SessionReads
) -> ActivityResolver:
    """Bind the callbacks used by both HTTP resources in one workspace.

    Returns
    -------
    ActivityResolver
        For example, a batch can restore all candidates in one store call.
    """

    async def restore(projections: list[Projection]) -> list[StoredActivity]:
        """Translate the private cache marker into an explicit hit.

        Returns
        -------
        list[StoredActivity]
            For example, an untouched metadata row is a cache miss.
        """
        views = await storage_call(store.restore_activity(projections))
        return [
            StoredActivity(view, cached=view.get("activitySource") == "lazy")
            for view in views
        ]

    return ActivityResolver(
        workspace_id=reads.queries.workspace_id,
        projection=reads.queries.projection,
        restore=restore,
        observe=reads.activity_result,
        project=_project,
        remember=lambda view: storage_call(store.remember_activity(view)),
    )
