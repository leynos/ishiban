"""Adapt the local activity sidecar for single and batch HTTP requests.

Only this binding maps stored markers into cache hits and applies a live
observation to the original metadata before the store checks its revision.
"""

import typing as typ

from ishiban.activity_resolution import ActivityResolver, StoredActivity
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.projections import apply_observation
from ishiban.storage.session_queries import projection_row, session_projection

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
    row = projection_row(previous)
    projection = apply_observation(row, observed, 0, observed_at)
    for key in (
        "machineId",
        "title",
        "archived",
        "removed",
        "lastEvidenceGeneration",
    ):
        projection[key] = row.get(key)
    projection["_sourceGeneration"] = generation
    projection["activitySource"] = "lazy"
    return session_projection(projection)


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
        rows = [projection_row(view) for view in projections]
        views = await storage_call(store.restore_activity(rows))
        return [
            StoredActivity(
                session_projection(view), cached=view.get("activitySource") == "lazy"
            )
            for view in views
        ]

    async def remember(view: Projection) -> Projection | None:
        """Save under the captured revision and decode the accepted view.

        Returns
        -------
        Projection or None
            For example, a rejected generation yields no projection.
        """
        saved = await storage_call(store.remember_activity(projection_row(view)))
        return session_projection(saved) if saved is not None else None

    return ActivityResolver(
        workspace_id=reads.queries.workspace_id,
        projection=reads.queries.projection,
        restore=restore,
        observe=lambda key, view: reads.activity_result(key, projection_row(view)),
        project=_project,
        remember=remember,
    )
