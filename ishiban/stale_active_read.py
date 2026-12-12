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
