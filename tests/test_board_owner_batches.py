"""Check workspace-scoped owner lookup across SQLite parameter batches."""

import typing as typ

import pytest
import pytest_asyncio
from hypothesis import example, given, settings
from hypothesis import strategies as st
from sqlalchemy import event
from storage_support import opened_store

from ishiban.session_registry import ExternalSessionRef
from ishiban.storage.models import session_bindings

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.storage import Store

    type Owners = dict[str, ExternalSessionRef]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def populated_registry(
    tmp_path_factory: pytest.TempPathFactory,
) -> cabc.AsyncIterator[tuple[Store, Owners]]:
    """Share an immutable registry and independently queried single-ID oracle.

    Yields
    ------
    tuple
        A store with more than two batches of owners and their expected values.
    """
    async with opened_store(tmp_path_factory.mktemp("owners")) as store:
        registry = store.registry
        bindings = [
            {
                "workspace_id": workspace,
                "session_id": str(index),
                "provider_instance": f"peer-{index % 3}",
                "upstream_workspace": workspace,
                "external_id": str(index),
            }
            for workspace in ("w1", "other")
            for index in range(1001)
        ]
        async with registry.engine.begin() as connection:
            await connection.execute(session_bindings.insert(), bindings)
        expected = {}
        for index in range(1001):
            key = str(index)
            owner = await registry.owner(key)
            assert owner is not None, "Every seeded public ID is bound."
            assert owner == ExternalSessionRef(f"peer-{index % 3}", "w1", key), (
                "Resolve the owner in this workspace."
            )
            expected[key] = owner
        yield store, expected


@pytest.mark.asyncio(loop_scope="module")
@settings(deadline=None, max_examples=12)
@given(size=st.integers(0, 1002), offset=st.integers(0, 1001))
@example(size=0, offset=0)
@example(size=500, offset=0)
@example(size=501, offset=0)
@example(size=1000, offset=0)
@example(size=1001, offset=0)
@example(size=1002, offset=0)
async def test_owner_batch_matches_individual_queries(
    populated_registry: tuple[Store, Owners], size: int, offset: int
) -> None:
    """Exercise full batches, tails, missing IDs and a colliding workspace."""
    store, expected = populated_registry
    keys = {str((index + offset) % 1002) for index in range(size)}
    engine = store.registry.engine.sync_engine
    sizes: list[int] = []

    def count_keys(
        _conn: object,
        _cursor: object,
        statement: str,
        parameters: tuple[object, ...],
        *_args: object,
    ) -> None:
        """Exclude the workspace parameter from each SQLite statement."""
        if statement.startswith("SELECT"):
            sizes.append(len(parameters) - 1)

    event.listen(engine, "before_cursor_execute", count_keys)
    try:
        result = await store.registry.owners(keys)
    finally:
        event.remove(engine, "before_cursor_execute", count_keys)
    assert result == {key: expected[key] for key in keys if key in expected}, (
        "Match individual ownership and omit unbound IDs."
    )
    full, tail = divmod(size, 500)
    assert sizes == [500] * full + ([tail] if tail else []), (
        "Bound SQLite parameters and skip empty lookups."
    )
