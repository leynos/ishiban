"""Pure runtime-field selection and revision-safe sidecar overlays."""

import msgspec

from ishiban.storage.projection_evidence import projection_enrichment_fence

RUNTIME_FIELDS = (
    "state",
    "latestTurn",
    "activeTurns",
    "lastObservedAt",
    "source",
    "freshness",
)


def _activity_revision(projection: dict[str, object]) -> int | None:
    """Parse the optional activity-event revision, defaulting a missing value to zero.

    Returns
    -------
    int or None
        Parsed event revision, or ``None`` if the supplied value is invalid.
    """
    value = projection.get("lastActivityEventId", 0)
    match value:
        case None:
            return 0
        case bool():
            return None
        case int() if value >= 0:
            return value
        case str() if value.isdecimal():
            return int(value)
        case _:
            return None


def _runtime_json(projection: dict[str, object]) -> str:
    """Serialize only runtime fields, excluding durable metadata and identifiers.

    Returns
    -------
    str
        Compact JSON containing only known runtime projection fields.
    """
    runtime = {
        field: projection[field] for field in RUNTIME_FIELDS if field in projection
    }
    if "_sourceGeneration" in projection or "providerInstance" in projection:
        runtime["_sourceGeneration"] = projection.get(
            "_sourceGeneration", projection.get("lastMetadataGeneration")
        )
    return msgspec.json.encode(runtime).decode("utf-8")


def _cache_candidate_session_id(projection: dict[str, object]) -> str | None:
    """Return an unknown projection's identity when its overlay guard is valid.

    Returns
    -------
    str or None
        Eligible session ID, or ``None`` when the projection must stay unchanged.
    """
    if projection.get("state") != "unknown":
        return None
    if projection.get("removed", False) is not False:
        return None
    session_id = projection.get("sessionId")
    if not isinstance(session_id, str) or not session_id:
        return None
    if _activity_revision(projection) is None:
        return None
    return session_id


def _matches_owner_generation(
    projection: dict[str, object], runtime: dict[str, object], generation: int | None
) -> bool:
    """Retain legacy restart semantics and fence independently connected peers.

    Returns
    -------
    bool
        For example, a peer cache entry without a generation is a miss.
    """
    if "providerInstance" not in projection:
        return True
    saved = runtime.get("_sourceGeneration")
    return type(saved) is int and generation == saved


def _merge_projection(
    projection: dict[str, object],
    cache_record: tuple[int, str] | None,
    generation: int | None = None,
) -> dict[str, object]:
    """Overlay cached runtime only when no newer activity event supersedes it.

    Returns
    -------
    dict of str to object
        A copy of the incoming projection with eligible cached runtime restored.
    """
    if _cache_candidate_session_id(projection) is None:
        return dict(projection)
    if cache_record is None:
        return dict(projection)
    activity_revision = _activity_revision(projection)
    if (
        activity_revision is None
        or max(activity_revision, projection_enrichment_fence(projection))
        > cache_record[0]
    ):
        return dict(projection)
    try:
        runtime = msgspec.json.decode(cache_record[1], type=dict[str, object])
    except msgspec.DecodeError:
        return dict(projection)
    if not _matches_owner_generation(projection, runtime, generation):
        return dict(projection)
    restored = dict(projection)
    restored.update({
        field: runtime[field] for field in RUNTIME_FIELDS if field in runtime
    })
    restored["activitySource"] = "lazy"
    return restored


def projection_revision(projection: dict[str, object]) -> int:
    """Parse the original durable projection revision.

    Returns
    -------
    int
        Non-negative journal revision used to reject stale cache writes.

    Raises
    ------
    TypeError
        If the projection revision has an invalid type.
    ValueError
        If the projection revision is negative.
    """
    value = projection.get("lastEventId")
    match value:
        case bool():
            raise TypeError
        case int() if value < 0:
            raise ValueError
        case int():
            return value
        case str() if value.isdecimal():
            return int(value)
        case _:
            raise TypeError
