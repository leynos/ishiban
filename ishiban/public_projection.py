"""Shape private session facts into public labels, links and bounded previews."""

import hashlib
import typing as typ

import msgspec

from ishiban.board_navigation import (
    BoundSession,
    NativeDestination,
    UnboundOwner,
    WebDestination,
)
from ishiban.enrichment_candidates import RecencyEvidence, recency_state
from ishiban.lody_links import native_lody_url
from ishiban.runtime_evidence import effective_activity_state
from ishiban.source_policy import COLLECTOR_PROVIDER, owns_collector

ACTIVE_TURN_PREVIEW_LIMIT = 100


def public_provider_name(instance: str) -> str:
    """Expose only opaque labels, even for an old address-shaped instance name.

    Returns
    -------
    str
        For example, even a single-label hostname receives a stable alias.
    """
    if owns_collector(instance):
        return instance
    return "source:" + hashlib.sha256(instance.encode()).hexdigest()


def _non_negative_int(value: object) -> int | None:
    """Accept only persisted non-negative integer watermarks.

    For example, a boolean or negative value is malformed persistence data
    and must not publish confirmed recency.

    Returns
    -------
    int or None
        Valid non-negative integer, otherwise ``None``.
    """
    match value:
        case bool():
            return None
        case int() if value >= 0:
            return value
        case _:
            return None


def _recency_evidence(projection: dict[str, object]) -> RecencyEvidence:
    """Decode the persisted fields that determine published recency state.

    For example, a checked projection without ``recencyActivityEventId`` has no
    confirmed execution basis and therefore publishes ``pending``.

    Returns
    -------
    RecencyEvidence
        Validated recency flag, consumed event ID and execution watermark.
    """
    return RecencyEvidence(
        recency_checked=projection.get("recencyChecked") is True,
        recency_activity_event_id=_non_negative_int(
            projection.get("recencyActivityEventId")
        ),
        activity_watermark=_non_negative_int(projection.get("lastActivityEventId", 0)),
    )


def _turn_fact(turn: dict[str, object]) -> bytes:
    """Encode meaningful turn facts; for example, omit observation timing.

    Returns
    -------
    bytes
        Stable JSON for the turn identity, state and optional error.
    """
    return msgspec.json.encode((
        turn.get("userTurnId"),
        turn.get("state"),
        turn.get("error"),
    ))


def public_session(projection: dict[str, object]) -> dict[str, object]:
    """Return a bounded response copy after any runtime cache overlay.

    For example, 101 private active turns become 100 preview turns and an
    exact count of 101, while the source projection remains complete.

    Returns
    -------
    dict[str, object]
        A public session with a stable full-set semantic revision.
    """
    turns = typ.cast("list[dict[str, object]]", projection.get("activeTurns", []))
    facts = sorted(_turn_fact(turn) for turn in turns)
    revision = hashlib.sha256(b"[" + b",".join(facts) + b"]").hexdigest()
    preview = sorted(
        turns, key=lambda turn: (_turn_fact(turn), msgspec.json.encode(turn))
    )[:ACTIVE_TURN_PREVIEW_LIMIT]
    result = {
        **projection,
        "activeTurns": preview,
        "activeTurnCount": len(turns),
        "activeTurnsTruncated": len(turns) > ACTIVE_TURN_PREVIEW_LIMIT,
        "activeTurnsRevision": revision,
    }
    # Pre-registry projections omit the owner. An invalid explicit value must
    # never grant a peer the primary collector's generation.
    instance = result.pop("providerInstance", COLLECTOR_PROVIDER)
    primary = isinstance(instance, str) and owns_collector(instance)
    result["isPrimarySource"] = primary
    if "providerInstance" in projection and isinstance(instance, str):
        result["providerInstance"] = public_provider_name(instance)
    result.pop("_enrichmentEvidenceEventId", None)
    result.pop("_messageEvidenceRevision", None)
    result["recencyState"] = recency_state(_recency_evidence(projection))
    raw_state = projection.get("state")
    if isinstance(raw_state, str):
        result["state"] = effective_activity_state(
            raw_state,
            has_background_task=bool(projection.get("hasBackgroundTask")),
        )
    return result


def _navigation(
    destination: WebDestination | NativeDestination | None,
) -> dict[str, str] | None:
    """Encode only destinations the corresponding browser adapter can open.

    Returns
    -------
    dict or None
        For example, a native destination exceeding the link limit is omitted.
    """
    match destination:
        case WebDestination(slug, external_id):
            return {"kind": "lody-web", "workspace": slug, "externalId": external_id}
        case NativeDestination(workspace, external_id) if native_lody_url(
            external_id, workspace
        ):
            return {
                "kind": "lody-native",
                "workspace": workspace,
                "externalId": external_id,
            }
        case _:
            return None


def public_board_session(
    projection: dict[str, object], access: BoundSession | UnboundOwner
) -> dict[str, object]:
    """Serialize the registry decision over the bounded session projection.

    Returns
    -------
    dict
        For example, a missing binding overrides any stale stored provider.
        A destination rejected during encoding leaves read actions untouched.
    """
    row = public_session(projection)
    if isinstance(access, UnboundOwner):
        return {
            **row,
            "isPrimarySource": False,
            "providerInstance": "unbound:",
            "supportedActions": [],
            "navigation": None,
        }
    target = _navigation(access.destination)
    actions: list[str] = list(access.operations)
    if target is not None:
        actions.append("open")
    return {
        **row,
        "isPrimarySource": owns_collector(access.provider),
        "providerInstance": public_provider_name(access.provider),
        "supportedActions": actions,
        "navigation": target,
    }
