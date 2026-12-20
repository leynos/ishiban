"""Check identity round trips, replay order and reversible legacy ownership.

Each example owns a disposable journal. The downgrade test compares the
migration guard with the set of owners reconstructible from real projections.
"""

import dataclasses as dc
import sqlite3
import tempfile
from pathlib import Path

import msgspec
import pytest
import storage_support as support
from hypothesis import example, given, settings
from hypothesis import strategies as st
from test_storage_catalogue import entry

from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef

_OPAQUE = st.text(min_size=1, max_size=15)
_REFS = st.builds(ExternalSessionRef, _OPAQUE, _OPAQUE, _OPAQUE)


@pytest.mark.asyncio
@settings(max_examples=12, deadline=None)
@given(refs=st.lists(_REFS, min_size=1, max_size=4, unique=True), parent=_OPAQUE)
@example(
    refs=[
        ExternalSessionRef("local", "w1", "s1"),
        ExternalSessionRef(LEGACY_PROVIDER, "w1", "s1"),
    ],
    parent=" .. ",
)
async def test_opaque_owners_and_late_parents(
    refs: list[ExternalSessionRef], parent: str
) -> None:
    """Each identity and its reserved parent survive repeated discovery."""
    with tempfile.TemporaryDirectory() as directory:
        async with support.opened_store(Path(directory)) as store:
            public = set()
            for ref in refs:
                ids = await store.registry.bind(ref, parent_external_id=parent)
                assert await store.registry.owner(ids.session_id) == ref, (
                    "Round-trip every opaque component."
                )
                assert (
                    await store.registry.bind(ref, parent_external_id=parent) == ids
                ), "Reuse a reservation."
                late = await store.registry.bind(dc.replace(ref, external_id=parent))
                assert ids.parent_session_id == late.session_id, (
                    "Reuse the parent within this namespace."
                )
                public.add(ids.session_id)
            assert len(public) == len(refs), "Distinct references cannot collapse."


@pytest.mark.asyncio
@settings(max_examples=12, deadline=None)
@given(
    operations=st.lists(
        st.sampled_from(("bind", "catalogue", "ingest", "peer")), min_size=1, max_size=8
    )
)
@example(operations=["bind"])
@example(operations=["ingest", "bind", "catalogue", "ingest"])
@example(operations=["catalogue", "peer", "bind", "peer"])
async def test_downgrade_requires_reconstructible_owners(operations: list[str]) -> None:
    """Only projected legacy identities can be recovered by the old schema."""
    legacy = ExternalSessionRef(LEGACY_PROVIDER, "w1", "s1")
    peer = dc.replace(legacy, provider_instance="local")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)
        owners = {}
        async with support.opened_store(path) as store:
            generation = await store.begin_generation()
            event = support.envelope(
                1, options=support.EventOptions(session=support.observed_session())
            )
            for operation in operations:
                ref = peer if operation == "peer" else legacy
                match operation:
                    case "ingest":
                        cursor = await store.ingest(event, generation)
                        assert await store.ingest(event, generation) == cursor, (
                            "Retain the original receipt."
                        )
                    case "catalogue":
                        await store.catalogue(entry(), generation)
                public = (await store.registry.bind(ref)).session_id
                assert owners.setdefault(ref, public) == public, (
                    "Rediscovery cannot reassign an owner."
                )
                assert await store.registry.owner(public) == ref, (
                    "Match each owner exactly."
                )
        database = path / "ishiban.sqlite3"
        if "peer" in operations or not {"catalogue", "ingest"}.intersection(operations):
            with pytest.raises(RuntimeError, match="would lose session ownership"):
                support.downgrade_database(database, "0003_skipped_stream_events")
        else:
            support.downgrade_database(database, "0003_skipped_stream_events")
        async with support.opened_store(path) as reopened:
            for ref, public in owners.items():
                assert await reopened.registry.owner(public) == ref, (
                    "Preserve ownership after the upgrade or refusal."
                )


# Legacy identifiers came from CLI arguments, which cannot contain NUL.
_LEGACY_ID = st.text(
    alphabet=st.characters(codec="utf-8", exclude_characters="\x00"),
    min_size=1,
    max_size=12,
)
_PARENT = st.none() | _LEGACY_ID
type LegacyRow = tuple[str, str | None, str | None]


async def _seed_history(
    directory: Path, rows: list[LegacyRow], extra: set[str]
) -> None:
    """Publish two catalogue revisions and reserve any additional identities."""
    async with support.opened_store(directory) as store:
        generation = await store.begin_generation()
        for session_id, previous, current in rows:
            for parent in (previous, current):
                row = msgspec.structs.replace(
                    entry(parent_session_id=parent), session_id=session_id
                )
                await store.catalogue(row, generation)
        for session_id in extra:
            await store.registry.bind(
                ExternalSessionRef(LEGACY_PROVIDER, "w1", session_id)
            )


@pytest.mark.asyncio
@settings(max_examples=12, deadline=None)
@given(
    rows=st.lists(st.tuples(_LEGACY_ID, _PARENT, _PARENT), min_size=1, max_size=3),
    extra=st.sets(_LEGACY_ID, max_size=2),
)
@example(rows=[("s1", "old", "current"), ("s2", "s1", None)], extra={"old"})
@example(rows=[("v/1", " .. ", "v/2")], extra={"V/2"})
async def test_downgrade_preserves_generated_legacy_history(
    rows: list[LegacyRow], extra: set[str]
) -> None:
    """Only session and parent references in either revision can be rebuilt."""
    recoverable = {value for row in rows for value in row if value is not None}
    expected = recoverable | extra
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)
        database = path / "ishiban.sqlite3"
        await _seed_history(path, rows, extra)
        if expected <= recoverable:
            support.downgrade_database(database, "0003_skipped_stream_events")
        else:
            with pytest.raises(RuntimeError, match="would lose session ownership"):
                support.downgrade_database(database, "0003_skipped_stream_events")
        async with support.opened_store(path) as reopened:
            for session_id in expected:
                assert await reopened.registry.owner(session_id) == ExternalSessionRef(
                    LEGACY_PROVIDER, "w1", session_id
                ), "Keep each exact legacy owner after upgrading or refusing."
        with sqlite3.connect(database) as connection:
            public = {
                row[0]
                for row in connection.execute("SELECT session_id FROM session_bindings")
            }
        assert public == expected, "Never introduce an owner during reconstruction."
