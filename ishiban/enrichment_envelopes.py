"""Build deduplicatable envelopes for collector-owned targeted observations.

Collector enrichment and stale-active reconciliation turn one verified
persisted observation into a version-one journal snapshot envelope. Stream
identity is deterministic from the caller's prefix, generation, session ID and
expected activity-event watermark, so replaying the same targeted read
deduplicates instead of appending duplicate history. The enrichment prefix also
includes the private execution fence, allowing a fresh read after changed
evidence to remain distinct.

``ishiban.enrichment_commits`` and ``ishiban.stale_active_reconciler`` build
``ReconcileStamp`` values and envelopes with ``build_targeted_envelope`` or its
stale-reconciliation wrapper, and ``ishiban.storage.enrichment_writer``
validates the envelope before committing. This module builds values only; it
has no storage, transport or logging side effects.
"""

import dataclasses as dc
import typing as typ

from ishiban.domain import Envelope

if typ.TYPE_CHECKING:
    from ishiban.domain import ObservedSession


@dc.dataclass(frozen=True, slots=True)
class ReconcileStamp:
    """Generation, watermark, and wall-clock timestamp for one targeted event."""

    generation: int
    expected_activity_event_id: int
    observed_at: int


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
