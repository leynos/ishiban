"""Verify durable session ownership across catalogue, observation and upgrade."""

import asyncio
import contextlib
import dataclasses as dc
import sqlite3
from pathlib import Path
from unittest import mock

import msgspec
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from storage_support import EventOptions, envelope, observed_session, opened_store
from test_storage_catalogue import entry

from ishiban.domain import Turn
from ishiban.session_registry import (
    LEGACY_PROVIDER,
    ExternalSessionRef,
    SessionIdentityConflictError,
    SessionIds,
    SessionRegistry,
    legacy_references,
    public_candidate,
)
from ishiban.storage import Store


@pytest.mark.asyncio
async def test_provider_namespace_and_late_parent(tmp_path: Path) -> None:
    """Bind equal raw IDs separately and reserve an absent parent through restart."""
    ref = ExternalSessionRef("local", "w1", "s1")
    parent = dc.replace(ref, external_id=" .. ")
    async with opened_store(tmp_path) as store:
        registry: SessionRegistry = store.registry
        child = await registry.bind(ref, parent_external_id=parent.external_id)
        others = [
            dc.replace(ref, provider_instance=LEGACY_PROVIDER),
            dc.replace(ref, upstream_workspace="W1"),
            dc.replace(ref, external_id="S1"),
        ]
        ids = {(await registry.bind(other)).session_id for other in others}
        assert len(ids | {child.session_id}) == 4, (
            "Each provider, workspace and exact ID must remain distinct."
        )
        assert await registry.owner("missing") is None, (
            "An unknown session must have no fallback."
        )
        assert await store.current_cursor() == 0, (
            "Discovery must leave the journal untouched."
        )

    async with opened_store(tmp_path) as restarted:
        registry = restarted.registry
        assert await registry.owner(child.session_id) == ref, (
            "Restart must preserve the original owner."
        )
        first, second = await asyncio.gather(
            registry.bind(parent), registry.bind(parent)
        )
        assert first == second, "Concurrent discoveries must converge."
        assert first.session_id == child.parent_session_id, (
            "Parent discovery must reuse the reserved ID."
        )
        assert await registry.owner(first.session_id) == parent, (
            "The parent must belong to the same provider."
        )


@pytest.mark.asyncio
async def test_collision_cannot_redirect_an_existing_binding(tmp_path: Path) -> None:
    """Reject a legacy ID colliding with an allocated ID without changing ownership."""
    ref = ExternalSessionRef("offline", "remote", "s1")
    async with opened_store(tmp_path) as store:
        public = await store.registry.bind(ref)
        generation = await store.begin_generation()
        conflicting = msgspec.structs.replace(entry(), session_id=public.session_id)
        with pytest.raises(
            SessionIdentityConflictError, match="identity_conflict"
        ) as collision:
            await store.catalogue(conflicting, generation)
        assert public.session_id not in str(collision.value), (
            "Keep identifiers out of diagnostic text."
        )
        assert await store.registry.owner(public.session_id) == ref, (
            "Collision must leave ownership unchanged."
        )
        assert await store.session_projection(public.session_id) is None, (
            "A conflicting catalogue must leave no projection."
        )


@pytest.mark.asyncio
async def test_observer_first_registers_lody_transactionally(tmp_path: Path) -> None:
    """Roll back invalid events and keep duplicate replay free of side effects."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        with pytest.raises(ValueError, match="Missing session observation"):
            await store.ingest(
                envelope(
                    1, options=EventOptions(event_type="session.changed", session=None)
                ),
                generation,
            )
        assert await store.registry.owner("s1") is None, (
            "Rejected input must leave no binding."
        )
        event = envelope(1, options=EventOptions(session=observed_session()))
        cursor = await store.ingest(event, generation)
        assert await store.registry.owner("s1") == ExternalSessionRef(
            LEGACY_PROVIDER, "w1", "s1"
        ), "An observer can establish ownership before discovery."
        assert await store.ingest(event, generation) == cursor, (
            "Replay must return the original cursor."
        )
        assert await store.current_cursor() == cursor, (
            "Replay must leave journal order unchanged."
        )


def _downgrade(database: Path) -> None:
    """Use the real downgrade to prepare an upgrade or check ownership refusal."""
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    engine = create_engine(f"sqlite:///{database}")
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0003_skipped_stream_events")
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_refuse_to_discard_provider_ownership(tmp_path: Path) -> None:
    """Prevent a downgrade followed by a false Lody attribution on upgrade."""
    ref = ExternalSessionRef("retired", "remote", "s1")
    async with opened_store(tmp_path) as store:
        binding = await store.registry.bind(ref)
    with pytest.raises(
        RuntimeError, match=r"would lose session ownership.*unrecoverable=1"
    ):
        _downgrade(tmp_path / "ishiban.sqlite3")
    async with opened_store(tmp_path) as restarted:
        assert await restarted.registry.owner(binding.session_id) == ref, (
            "A refused downgrade must retain the retired owner."
        )


@pytest.mark.asyncio
async def test_upgrade_preserves_evidence_and_pending_parent(tmp_path: Path) -> None:
    """Upgrade existing catalogue, turns and cached activity without rewriting IDs."""
    database = tmp_path / "ishiban.sqlite3"
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.catalogue(entry(parent_session_id="historical"), generation)
        await store.catalogue(entry(parent_session_id="late"), generation)
        assert await store.registry.owner("late") == ExternalSessionRef(
            LEGACY_PROVIDER, "w1", "late"
        ), "The catalogue must reserve the absent parent."
        session = observed_session(latest_turn=Turn("turn", "completed"))
        session = msgspec.structs.replace(session, session_id="other")
        event = envelope(1, options=EventOptions(session=session))
        await store.ingest(
            msgspec.structs.replace(event, session_id="other"), generation
        )
        before = await store.detail("other")
        assert before, "The seeded session must have details."
        assert before["turns"], "The fixture must contain a durable turn."
        previous = await store.session_projection("s1")
        assert previous, "The catalogue session must be present."
        restored = await store.remember_activity({**previous, "state": "idle"})
        assert restored, "The sidecar must restore the seeded activity."
        assert restored["activitySource"] == "lazy", (
            "The fixture must exercise lazy activity."
        )
        cached = await store.activity_snapshot()

    with contextlib.closing(sqlite3.connect(database)) as connection:
        rows = connection.execute("SELECT * FROM source_events ORDER BY id").fetchall()
    _downgrade(database)
    async with opened_store(tmp_path) as upgraded:
        for name in ("s1", "other", "late", "historical"):
            assert await upgraded.registry.owner(name) == ExternalSessionRef(
                LEGACY_PROVIDER, "w1", name
            ), "Upgrade must bind every original ID."
        assert await upgraded.detail("other") == before, (
            "Turn evidence must survive upgrade."
        )
        assert await upgraded.activity_snapshot() == cached, (
            "The sidecar must still match existing sessions."
        )
    with contextlib.closing(sqlite3.connect(database)) as connection:
        assert (
            connection.execute("SELECT * FROM source_events ORDER BY id").fetchall()
            == rows
        ), "Journal payloads must remain byte-identical."


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["turn.started", "turn.finished", "session.removed"])
async def test_foreign_embedded_id_cannot_bypass_owner(
    tmp_path: Path, kind: str
) -> None:
    """Reject a legacy writer whose embedded session distracts from the target."""
    async with opened_store(tmp_path) as store:
        owner = ExternalSessionRef("retired", "remote", "external")
        target = await store.registry.bind(owner)
        generation = await store.begin_generation()
        before = await store.current_cursor()
        options = EventOptions(
            event_type=kind, session=observed_session(), user_turn_id="turn"
        )
        record = msgspec.structs.replace(
            envelope(1, options=options), session_id=target.session_id
        )
        with pytest.raises(ValueError, match="Conflicting session identities"):
            await store.ingest(record, generation)
        assert await store.registry.owner(target.session_id) == owner, (
            "The original binding must be authoritative."
        )
        assert await store.registry.owner("s1") is None, (
            "Rejected input must not register an unrelated session."
        )
        assert await store.current_cursor() == before, "No journal append is allowed."


@pytest.mark.parametrize(
    "component", ["provider_instance", "upstream_workspace", "external_id"]
)
def test_reference_preserves_nonempty_components(component: str) -> None:
    """Reject only absent identifiers and keep opaque whitespace unchanged."""
    ref = ExternalSessionRef(" ", "  ", "   ")
    assert (ref.provider_instance, ref.upstream_workspace, ref.external_id) == (
        " ",
        "  ",
        "   ",
    ), "Opaque IDs must not be trimmed."
    with pytest.raises(ValueError, match=component):
        dc.replace(ref, **{component: ""})


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ready", "error"])
async def test_source_event_does_not_reserve_session(tmp_path: Path, kind: str) -> None:
    """Readiness and diagnostics bypass session binding even with an incidental ID."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        before = await store.current_cursor()
        event = envelope(1, options=EventOptions(event_type=kind))
        cursor = await store.ingest(event, generation)
        assert cursor > before, "A collector event must advance the workspace journal."
        assert await store.registry.owner("s1") is None, (
            "No source event owns a session."
        )


@pytest.mark.asyncio
async def test_owner_lookup_is_read_only(tmp_path: Path) -> None:
    """Prohibit even idempotent writes on lookup of known or unknown IDs."""
    async with opened_store(tmp_path) as store:
        ref = ExternalSessionRef("local", "w1", "child")
        allocated = await store.registry.bind(ref)
        statements = mock.Mock()
        engine = store._engine.sync_engine
        event.listen(engine, "before_cursor_execute", statements)
        try:
            assert await store.registry.owner(allocated.session_id) == ref, (
                "Find an existing owner without a write."
            )
            assert await store.registry.owner("absent") is None, (
                "Missing IDs must remain unbound."
            )
        finally:
            event.remove(engine, "before_cursor_execute", statements)
        verbs = [call.args[2].split()[0].upper() for call in statements.call_args_list]
        assert verbs.count("SELECT") == 2, "Observe both owner queries."
        assert set(verbs) <= {"BEGIN", "SELECT"}, (
            "Each owner lookup must read without writing on its connection."
        )


def test_offline_downgrade_requires_ownership_check() -> None:
    """A static SQL script cannot prove that a downgrade preserves every owner."""
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.attributes["connection"] = None
    with pytest.raises(RuntimeError, match="online downgrade"):
        command.downgrade(
            config, "0004_session_bindings:0003_skipped_stream_events", sql=True
        )


@pytest.mark.asyncio
async def test_malformed_projection_cannot_invent_parent(tmp_path: Path) -> None:
    """A malformed legacy projection still has a valid indexed session identity."""
    database = tmp_path / "ishiban.sqlite3"
    async with opened_store(tmp_path) as store:
        await store.catalogue(entry(), await store.begin_generation())
    _downgrade(database)
    with contextlib.closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("UPDATE sessions SET projection_json = '{'")
    async with opened_store(tmp_path) as upgraded:
        assert await upgraded.registry.owner("s1") == ExternalSessionRef(
            LEGACY_PROVIDER, "w1", "s1"
        ), "Keep the indexed identity."
    with contextlib.closing(sqlite3.connect(database)) as connection:
        assert connection.execute(
            "SELECT count(*) FROM session_bindings"
        ).fetchone() == (1,), "Bind no fabricated parents."


def test_legacy_policy_keeps_only_matching_namespace() -> None:
    """Resolve owners and parent references without consulting SQLite."""
    child = ExternalSessionRef(LEGACY_PROVIDER, "w1", "s1")
    parent = dc.replace(child, external_id="late")
    assert legacy_references("w1", entry(parent_session_id="late")) == (
        child,
        parent,
    ), "Reserve the absent parent."
    assert legacy_references("w1", envelope(1)) == (child,), "Keep the targeted ID."
    assert public_candidate("w1", child, lambda: "generated") == "s1", (
        "Preserve original hosted links."
    )
    assert public_candidate("w2", child, lambda: "generated") == "generated", (
        "Allocate across workspaces."
    )


@pytest.mark.asyncio
async def test_injected_public_ids(tmp_path: Path) -> None:
    """A non-legacy binding uses the supplied ID factory for both generations."""
    values = iter(("chosen-child", "chosen-parent"))
    store = Store(
        f"sqlite+aiosqlite:///{tmp_path / 'chosen.sqlite3'}",
        "w1",
        new_session_id=values.__next__,
    )
    try:
        await store.initialize()
        ids = await store.registry.bind(
            ExternalSessionRef("local", "other", "s1"), parent_external_id="s2"
        )
        assert ids == SessionIds("chosen-child", "chosen-parent"), (
            "Only the factory selects these candidates."
        )
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_failed_projection_rolls_back_child_and_parent(tmp_path: Path) -> None:
    """Force SQLite to abort after both catalogue bindings were reserved."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        before = await store.current_cursor()
        async with store._engine.begin() as connection:
            await connection.exec_driver_sql(
                "CREATE TRIGGER reject_projection BEFORE INSERT ON sessions "
                "BEGIN SELECT RAISE(ABORT, 'projection unavailable'); END"
            )
        with pytest.raises(IntegrityError, match="projection unavailable"):
            await store.catalogue(entry(parent_session_id="late"), generation)
        for session_id in ("s1", "late"):
            assert await store.registry.owner(session_id) is None, (
                "Roll back both reservations."
            )
        assert await store.current_cursor() == before, "Roll back the event too."
