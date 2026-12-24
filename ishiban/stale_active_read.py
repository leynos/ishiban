"""Classify targeted persisted-activity reads for stale reconciliation.

``LazyActivity.read_outcome`` returns one of three typed ``ReadOutcome``
values: ``ObservedRead`` when a verified persisted observation is available,
``IneligibleRead`` when a complete response held no usable observation, and
``UnavailableRead`` when the bounded read failed or admission was refused.

``classify_reconcile_read`` turns a ``ReadOutcome`` into
``ClassifiedReconcileRead`` for ``stale_active_reconciler``: either an
``EligibleReconcileRead`` carrying a synced observation, or a
``RejectedReconcileRead`` naming the fixed reason (``not_synced``,
``ineligible`` or ``unavailable``) it cannot be published. Both steps are pure
and side-effect free; the reconciler owns caching, counting and the guarded
store commit. ``TargetedReader`` is the port that supplies those outcomes.
"""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    from ishiban.domain import ObservedSession


@dc.dataclass(frozen=True, slots=True)
class ObservedRead:
    """A verified persisted session observation is available."""

    observed: ObservedSession


@dc.dataclass(frozen=True, slots=True)
class IneligibleRead:
    """A complete response supplied no eligible persisted observation."""


@dc.dataclass(frozen=True, slots=True)
class UnavailableRead:
    """The bounded read failed or admission was unavailable."""


type ReadOutcome = ObservedRead | IneligibleRead | UnavailableRead
type ReadRejectionReason = typ.Literal["ineligible", "unavailable", "not_synced"]


class TargetedReader(typ.Protocol):
    """One generation-owned targeted reader with explicit close ownership."""

    async def read_outcome(
        self, session_id: str, revision: int, *, catalogue_revision: int | None = None
    ) -> ReadOutcome:
        """Return the typed persisted observation or failure category."""
        ...

    async def close(self) -> None:
        """Cancel and reap any reader-owned work."""
        ...


@dc.dataclass(frozen=True, slots=True)
class EligibleReconcileRead:
    """One synced persisted observation eligible for a guarded store commit."""

    observed: ObservedSession


@dc.dataclass(frozen=True, slots=True)
class RejectedReconcileRead:
    """One targeted read rejected before the publication fence."""

    reason: ReadRejectionReason


type ClassifiedReconcileRead = EligibleReconcileRead | RejectedReconcileRead


def classify_reconcile_read(read: ReadOutcome) -> ClassifiedReconcileRead:
    """Separate typed read policy from counting and store publication.

    Returns
    -------
    ClassifiedReconcileRead
        A synced observation or the fixed reason it cannot be published.
    """
    match read:
        case ObservedRead(observed) if observed.freshness == "synced":
            return EligibleReconcileRead(observed)
        case ObservedRead():
            return RejectedReconcileRead("not_synced")
        case IneligibleRead():
            return RejectedReconcileRead("ineligible")
        case UnavailableRead():
            return RejectedReconcileRead("unavailable")
        case _:
            return RejectedReconcileRead("unavailable")
