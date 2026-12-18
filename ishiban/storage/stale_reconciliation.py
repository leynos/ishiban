"""Typed results and envelope fixtures for targeted stale-active writes.

``Store.reconcile_stale_observation`` delegates to
``ishiban.storage.enrichment_writer.reconcile_stale_observation`` through the
store's shared ``StoreEnrichment`` transaction owner. It returns ``Committed``
with the new local cursor or ``Rejected`` with the fixed reason the guarded
write was declined.
"""

import dataclasses as dc
import typing as typ

from ishiban.enrichment_envelopes import build_targeted_envelope

if typ.TYPE_CHECKING:
    from ishiban.domain import Envelope, ObservedSession

type ReconcileRejectionReason = typ.Literal[
    "missing", "not_stale", "refused_preserved_evidence"
]


@dc.dataclass(frozen=True, slots=True)
class Committed:
    """A targeted observation replaced a still-stale projection."""

    cursor: int


@dc.dataclass(frozen=True, slots=True)
class Rejected:
    """A guarded write declined and left the winning projection intact."""

    reason: ReconcileRejectionReason


type ReconcileResult = Committed | Rejected


@dc.dataclass(frozen=True, slots=True)
class ReconcileStamp:
    """Generation, watermark, and wall-clock timestamp for one reconcile event."""

    generation: int
    expected_activity_event_id: int
    observed_at: int


def build_reconcile_envelope(
    workspace_id: str,
    observed: ObservedSession,
    stamp: ReconcileStamp,
) -> Envelope:
    """Wrap one targeted persisted observation in a deduplicatable v1 envelope.

    This delegates to the shared builder so stale reconciliation and quiet
    enrichment keep the same deterministic per-generation stream shape, with
    the ``reconcile`` prefix distinguishing this writer's stream.

    Returns
    -------
    domain.Envelope
        Snapshot envelope with a deterministic per-generation stream identity.
    """
    return build_targeted_envelope(workspace_id, observed, stamp, prefix="reconcile")
