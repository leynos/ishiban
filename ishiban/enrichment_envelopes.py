"""Build deduplicatable envelopes for collector-owned targeted observations."""

import typing as typ

from ishiban.domain import Envelope

if typ.TYPE_CHECKING:
    from ishiban.domain import ObservedSession
    from ishiban.stale_active_reconciler import ReconcileStamp


def build_targeted_envelope(
    workspace_id: str,
    observed: ObservedSession,
    stamp: ReconcileStamp,
    *,
    prefix: str = "enrich",
) -> Envelope:
    """Wrap a targeted observation in a deterministic v1 journal envelope.

    For example, changing the prefix after a new private execution fence gives
    a fresh stream without changing the public activity watermark.

    Returns
    -------
    Envelope
        Snapshot envelope with a per-generation stream identity.
    """
    stream_id = (
        f"{prefix}:{stamp.generation}:{observed.session_id}"
        f":{stamp.expected_activity_event_id}"
    )
    return Envelope(
        version=1,
        stream_id=stream_id,
        sequence=1,
        observed_at=stamp.observed_at,
        workspace_id=workspace_id,
        type="snapshot",
        session_id=observed.session_id,
        session=observed,
    )
