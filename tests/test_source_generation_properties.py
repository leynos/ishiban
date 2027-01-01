"""Model generation fences and independent checkpoints against real journals.

Each generated history shares one workspace and stream name across two sources.
The model tracks the largest accepted sequence separately from journal order.
"""

import dataclasses as dc
import tempfile
import typing as typ
from pathlib import Path

import hypothesis as hyp
import msgspec
import pytest
import storage_support as support
from hypothesis import strategies as st
from test_source_replay import _snapshot
from test_storage_catalogue import entry

from ishiban.collector_health import StoreHealth
from ishiban.observation_journal import SourceIdentityError, SupersededGenerationError
from ishiban.session_registry import ExternalSessionRef
from ishiban.source_health import HealthReport, HealthState
from ishiban.storage.source_health import HealthTransition, update_source

if typ.TYPE_CHECKING:
    from ishiban.storage import Store
    from ishiban.storage.source_journal import SourceJournal


@dc.dataclass(slots=True)
class _Peer:
    """Represent the model's last issued token and accepted high-water mark."""

    journal: SourceJournal
    public: str
    generation: int
    checkpoint: int | None = None
    is_disabled: bool = False

    async def publish(self, operation: str, sequence: int, generation: int) -> None:
        """Attempt a worker command such as an old catalogue publication."""
        match operation:
            case "health":
                await self.journal.health("following", generation)
            case "catalogue":
                candidate = msgspec.structs.replace(entry(), session_id=self.public)
                await self.journal.catalogue(candidate, generation)
            case _:
                await self.journal.ingest(_snapshot(sequence), generation)

    async def step(
        self, store: Store, operation: str, sequence: int, *, stale: bool
    ) -> None:
        """Apply one attempt and check rejected work leaves the journal intact."""
        if operation == "begin":
            self.generation = await self.journal.begin_generation()
            self.is_disabled = False
        elif operation == "disable":
            other = store.journal(
                self.journal.provider_instance, upstream_workspace="wrong"
            )
            with pytest.raises(SourceIdentityError):
                await other.begin_generation()
            self.is_disabled = True
        elif operation != "read":
            await self._attempt(store, operation, sequence, stale=stale)

    async def _attempt(
        self, store: Store, operation: str, sequence: int, *, stale: bool
    ) -> None:
        """Compare an attempted publication with the last issued worker token."""
        if self.is_disabled or stale:
            before = await store.snapshot()
            generation = self.generation - int(stale)
            with pytest.raises(SupersededGenerationError):
                await self.publish(operation, sequence, generation)
            assert await store.snapshot() == before, "Rejected writes cannot commit."
        else:
            await self.publish(operation, sequence, self.generation)
            if operation == "ingest":
                self.checkpoint = max(self.checkpoint or 0, sequence)


_STEP = st.tuples(
    st.sampled_from(("a", "b")),
    st.sampled_from(("begin", "ingest", "catalogue", "health", "disable", "read")),
    st.integers(1, 10),
    st.booleans(),
)


@pytest.mark.asyncio
@hyp.settings(max_examples=12, deadline=None)
@hyp.given(actions=st.lists(_STEP, min_size=1, max_size=10))
@hyp.example(
    actions=[
        ("a", "ingest", 1, False),
        ("a", "ingest", 7, False),
        ("a", "ingest", 3, False),
        ("a", "begin", 1, False),
        ("a", "ingest", 9, True),
        ("a", "catalogue", 1, True),
        ("a", "health", 1, True),
        ("a", "disable", 1, False),
        ("b", "ingest", 1, False),
        ("a", "ingest", 10, False),
        ("a", "begin", 1, False),
        ("a", "read", 1, False),
    ]
)
async def test_interleaved_source_generations(
    actions: list[tuple[str, str, int, bool]],
) -> None:
    """Check both checkpoints and the original workspace after every action."""
    with tempfile.TemporaryDirectory() as directory:
        async with support.opened_store(Path(directory)) as store:
            peers = {}
            for name in ("a", "b"):
                journal = store.journal(name)
                ids = await store.registry.bind(ExternalSessionRef(name, "w1", "s1"))
                peers[name] = _Peer(
                    journal, ids.session_id, await journal.begin_generation()
                )
            for name, operation, sequence, stale in actions:
                await peers[name].step(store, operation, sequence, stale=stale)
                for peer in peers.values():
                    actual = await peer.journal.checkpoint("stream-1")
                    assert actual == peer.checkpoint, "Count only accepted positions."
                assert (await store.snapshot())["workspaceId"] == "w1", (
                    "Keep workspace."
                )


async def _peer(store: Store) -> dict[str, object]:
    """Read the single peer's public health.

    Returns
    -------
    dict[str, object]
        The peer projection, verified against the latest replay frame.
    """
    snapshot = await store.snapshot()
    health = typ.cast("dict[str, object]", snapshot["collector"])
    events = await store.events(typ.cast("int", snapshot["cursor"]) - 1)
    assert events[0]["projection"] == health, "Replay must preserve both diagnostics."
    assert health["lastError"] == "Primary warning", "Preserve the primary diagnostic."
    return typ.cast("list[dict[str, object]]", health["sources"])[0]


@pytest.mark.asyncio
async def test_error_and_recovery_are_source_scoped(tmp_path: Path) -> None:
    """Replace an old diagnostic without exposing provider text to the board."""
    async with support.opened_store(tmp_path) as store:
        await store.health(
            "following", await store.begin_generation(), "Primary warning"
        )
        peer = store.journal("peer")
        generation = await peer.begin_generation()
        await peer.health("following", generation, "Earlier warning")
        error = msgspec.structs.replace(
            support.envelope(1), type="error", session_id=None, error="private\n" * 256
        )
        await peer.ingest(error, generation)
        failed = await _peer(store)
        assert failed["state"] == "error", "Expose the peer failure."
        assert failed["lastError"] == "Source reported an error.", "Use safe text."
        ready = msgspec.structs.replace(error, sequence=2, type="ready", error=None)
        await peer.ingest(ready, generation)
        recovered = await _peer(store)
        assert recovered["state"] == "catalogue_ready", "Accept recovery."
        assert recovered["lastError"] is None, "Clear the resolved error."
        await peer.ingest(error, generation)
        assert await _peer(store) == recovered, "Replaying the error cannot revive it."


@pytest.mark.asyncio
async def test_late_connecting_is_discarded_whole(tmp_path: Path) -> None:
    """Late diagnostic delivery cannot reset following or advance the cursor."""
    async with support.opened_store(tmp_path) as store:
        primary = await store.begin_generation()
        await store.health("following", primary, "Primary warning")
        peer = store.journal("peer")
        generation = await peer.begin_generation()
        current = await peer.health("following", generation, "Current")
        before = await store.snapshot()
        late = await peer.health("connecting", generation, "Late")
        assert not late.is_written, "Reject demotion."
        assert late.cursor == current.cursor, "Keep the following cursor."
        assert late.superseded_by == "following", "Name the phase that won."
        assert await store.snapshot() == before, "Retain state and diagnostic."
        is_stored = await StoreHealth(peer, generation).report(
            "catalogue_ready", "Late"
        )
        assert is_stored, "Report it again under the later phase."
        after = await _peer(store)
        assert after["state"] == "following", "Keep the later phase."
        assert after["lastError"] is not None, "Keep the error that came late."
        assert (await store.snapshot())["cursor"] != before["cursor"], "Store it once."


_PHASES = ("connecting", "catalogue_ready", "following")


async def _transition(peer: SourceJournal, state: str, action: HealthState) -> str:
    """Check a direct state update against the independent phase model.

    Returns
    -------
    str
        The expected next state, retaining disabled until restart.
    """
    expected = state != "disabled" and not (
        state in _PHASES
        and action in _PHASES
        and _PHASES.index(action) < _PHASES.index(state)
    )
    async with peer.write_lock, peer.engine.begin() as connection:
        decision = await update_source(connection, ("w1", "peer"), HealthReport(action))
    if not expected:
        assert decision is HealthTransition.STALE, "Reject a stale report in full."
        return state
    if state == action:
        assert decision is HealthTransition.REPEATED, "Keep repeated phases quiet."
    else:
        assert decision is HealthTransition.CHANGED, "Announce a new phase."
    return action


@pytest.mark.asyncio
@hyp.settings(max_examples=12, deadline=None)
@hyp.given(
    actions=st.lists(
        st.sampled_from((*_PHASES, "error", "disconnected", "disable", "restart")),
        min_size=1,
        max_size=12,
    )
)
@hyp.example(
    actions=["following", "connecting", "disable", "following", "restart", "following"]
)
async def test_secondary_phase_order(
    actions: list[HealthState | typ.Literal["disable", "restart"]],
) -> None:
    """Only a new generation can reactivate a disabled attachment."""
    with tempfile.TemporaryDirectory() as directory:
        async with support.opened_store(Path(directory)) as store:
            peer = store.journal("peer")
            foreign = store.journal("peer", upstream_workspace="other")
            await peer.begin_generation()
            state = "connecting"
            for action in actions:
                match action:
                    case "restart":
                        await peer.begin_generation()
                        state = "connecting"
                    case "disable":
                        with pytest.raises(SourceIdentityError):
                            await foreign.begin_generation()
                        state = "disabled"
                    case _:
                        state = await _transition(peer, state, action)
                health = typ.cast(
                    "dict[str, object]", (await store.snapshot())["collector"]
                )
                actual = typ.cast("list[dict[str, object]]", health["sources"])[0]
                assert actual["state"] == state, "Keep the last accepted phase."
