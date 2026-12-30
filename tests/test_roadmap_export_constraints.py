"""Check the cache constraints on files found at a roadmap commit."""

import typing as typ

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from ishiban.storage.remote_cache import RemoteCacheStore

if typ.TYPE_CHECKING:
    import pathlib


async def _insert_roadmap_export(
    cache: RemoteCacheStore, row: tuple[str | None, str | None, str | None]
) -> None:
    """Store one export row from its file path, blob and Markdown."""
    async with cache.engine.begin() as conn:
        await conn.execute(
            sa.text(
                "INSERT INTO roadmap_exports (repository, commit_oid, "
                "exporter_sha256, file_path, blob_oid, raw_markdown, cached_at) "
                "VALUES ('leynos/ishiban', 'c1', 'e1', :path, :blob, :text, "
                "'2026-12-26T00:00:00Z')"
            ),
            dict(zip(("path", "blob", "text"), row, strict=True)),
        )


@pytest.mark.parametrize(
    ("row", "constraint"),
    [
        (("docs/other.md", "b1", "# Goal"), "file_path IN"),
        (("docs/roadmap.md", "b1", None), "raw_markdown IS NULL"),
        ((None, None, "# Goal"), "raw_markdown IS NULL"),
        (("docs/roadmap.md", None, "# Goal"), "blob_oid IS NULL"),
        ((None, "b1", None), "blob_oid IS NULL"),
    ],
    ids=["other-file", "no-text", "text-only", "no-blob", "blob-only"],
)
@pytest.mark.asyncio
async def test_roadmap_export_rejects_a_partial_file(
    tmp_path: pathlib.Path,
    row: tuple[str | None, str | None, str | None],
    constraint: str,
) -> None:
    """A stored roadmap has a known path, a blob and text, or none of them."""
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        with pytest.raises(IntegrityError, match=f"CHECK.*{constraint}"):
            await _insert_roadmap_export(cache, row)
    finally:
        await cache.close()


@pytest.mark.parametrize(
    "row",
    [
        (None, None, None),
        ("docs/roadmap.md", "b1", "# Goal"),
        ("roadmap.md", "b1", ""),
    ],
    ids=["no-roadmap", "docs-file", "empty-root-file"],
)
@pytest.mark.asyncio
async def test_roadmap_export_accepts_a_whole_file_or_none(
    tmp_path: pathlib.Path, row: tuple[str | None, str | None, str | None]
) -> None:
    """A commit without a roadmap is a valid row, so it is not read again."""
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        await _insert_roadmap_export(cache, row)
        async with cache.engine.connect() as conn:
            stored = await conn.execute(
                sa.text("SELECT file_path, blob_oid, raw_markdown FROM roadmap_exports")
            )
            assert tuple(stored.one()) == row, "Keep the row as it was written."
    finally:
        await cache.close()
