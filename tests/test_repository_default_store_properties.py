"""Property tests for shared default-branch write, prune and seed semantics."""

import asyncio
import operator
import pathlib
import tempfile
import typing as typ

import hypothesis as hyp
from hypothesis import strategies as st
from storage_support import opened_store

from ishiban.default_branch_cache import DefaultBranchCache, SharedDefaultBranchFact
from ishiban.storage import repository_default_store as store_module

if typ.TYPE_CHECKING:
    import pytest

_REPOSITORIES = st.sampled_from([
    "example/a",
    "example/b",
    "example/c",
    "example/d",
])
_BRANCHES = st.sampled_from(["main", "develop", "trunk"])
_TIMES = st.floats(
    min_value=0.0,
    max_value=6000.0,
    allow_nan=False,
    allow_infinity=False,
)
_CLOCK = 5000.0


@st.composite
def _writes(draw: st.DrawFn) -> list[tuple[str, str, float, float]]:
    """Draw independent shared-default writes.

    Returns
    -------
    list of tuple
        Repository, branch, observation time and use time writes.
    """
    return draw(
        st.lists(
            st.tuples(_REPOSITORIES, _BRANCHES, _TIMES, _TIMES),
            max_size=8,
            unique_by=operator.itemgetter(2, 3),
        )
    )


def _merge_write(
    current: list[typ.Any], operation: tuple[str, str, float, float]
) -> None:
    """Merge one write into an existing model entry."""
    _, branch, observed_at, last_used_at = operation
    if observed_at > current[1]:
        current[0] = branch
        current[1] = observed_at
    current[2] = max(current[2], last_used_at)


def _apply_write(
    state: dict[str, list[typ.Any]],
    operation: tuple[str, str, float, float],
    cutoff: float,
) -> None:
    """Apply one write to the model when its observation is fresh."""
    repository, branch, observed_at, last_used_at = operation
    if observed_at < cutoff:
        return
    current = state.get(repository)
    if current is None:
        state[repository] = [branch, observed_at, last_used_at]
    else:
        _merge_write(current, operation)


def _prune(state: dict[str, list[typ.Any]], cutoff: float, capacity: int) -> None:
    """Drop expired model entries and keep the most recently used ones."""
    live = {key: value for key, value in state.items() if value[1] >= cutoff}
    ordered = sorted(
        live.items(),
        key=lambda item: (-item[1][2], -item[1][1], item[0]),
    )
    state.clear()
    state.update(ordered[:capacity])


def _model(
    operations: list[tuple[str, str, float, float]], capacity: int
) -> dict[str, SharedDefaultBranchFact]:
    """Apply writes and sequential pruning to an independent model.

    Returns
    -------
    dict of str to SharedDefaultBranchFact
        Expected branch facts after all writes.
    """
    cutoff = _CLOCK - store_module.DEFAULT_BRANCH_TTL_SECONDS
    state: dict[str, list[typ.Any]] = {}
    for operation in operations:
        _apply_write(state, operation, cutoff)
        _prune(state, cutoff, capacity)
    return {
        repository: SharedDefaultBranchFact(value[0], value[1], value[2])
        for repository, value in state.items()
    }


async def _exercise(
    operations: list[tuple[str, str, float, float]],
    directory: pathlib.Path,
    capacity: int,
) -> tuple[
    dict[str, SharedDefaultBranchFact],
    dict[str, SharedDefaultBranchFact],
]:
    """Write operations through the store and seed a target cache.

    Returns
    -------
    tuple of dict
        Stored facts and the target cache's seeded facts.
    """
    async with opened_store(directory, wall_clock=lambda: _CLOCK) as store:
        for repository, branch, observed_at, last_used_at in operations:
            await store.remember_repository_defaults({
                repository: SharedDefaultBranchFact(branch, observed_at, last_used_at)
            })
        stored = await store.repository_defaults()
        target = DefaultBranchCache(
            clock=lambda: 0.0,
            wall_clock=lambda: _CLOCK,
            capacity=capacity,
        )
        for repository, fact in stored.items():
            target.seed(repository, fact)
        seeded = target.facts()
    return stored, seeded


@hyp.given(operations=_writes())
@hyp.settings(
    max_examples=15,
    deadline=None,
    suppress_health_check=[hyp.HealthCheck.function_scoped_fixture],
)
def test_shared_store_matches_an_independent_write_model(
    operations: list[tuple[str, str, float, float]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Store writes and seeding match the newest-use, TTL and capacity model."""
    capacity = 2
    monkeypatch.setattr(store_module, "MAX_DEFAULT_BRANCH_ENTRIES", capacity)

    with tempfile.TemporaryDirectory() as directory:
        stored, seeded = asyncio.run(
            _exercise(operations, pathlib.Path(directory), capacity)
        )
    expected = _model(operations, capacity)
    # Mirror seed's own remaining-lifetime arithmetic, including float rounding.
    expected_seeded = {
        repository: fact
        for repository, fact in expected.items()
        if store_module.DEFAULT_BRANCH_TTL_SECONDS - max(0.0, _CLOCK - fact.observed_at)
        > 0
    }

    assert stored == expected, (
        "The store must match the independent write, TTL and prune model."
    )
    assert seeded == expected_seeded, (
        "Seeding must exclude an observation with no remaining lifetime and "
        "preserve every other stored fact exactly."
    )
