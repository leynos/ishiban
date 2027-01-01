"""Verify that document discovery invalidates cached exports from schema 2."""

import typing as typ

import pytest
from diagnostic_assertions import assert_warning_contract

from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_schema import SCHEMA_VERSION

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.asyncio
async def test_document_cache_replaces_schema_two(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A version change discards old contents as well as replacing the stamp."""
    old = RemoteCacheStore(tmp_path)
    await old.initialize()
    try:
        async with old.write() as connection:
            await connection.exec_driver_sql(
                "UPDATE cache_meta SET value = '2' WHERE key = 'schema_version'"
            )
            await connection.exec_driver_sql(
                "INSERT INTO cache_meta (key, value, updated_at) "
                "VALUES ('obsolete', 'sentinel', '2026-12-01T00:00:00Z')"
            )
    finally:
        await old.close()
    current = RemoteCacheStore(tmp_path)
    await current.initialize()
    try:
        assert await current.meta_value("schema_version") == str(SCHEMA_VERSION), (
            "Install the schema that stores document listings."
        )
        assert await current.meta_value("obsolete") is None, "Drop old rows."
    finally:
        await current.close()
    assert_warning_contract(
        caplog,
        [("ishiban.storage.remote_cache", "Remote cache reset category=storage")],
    )
