"""Typed outcomes for targeted persisted activity reads."""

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
