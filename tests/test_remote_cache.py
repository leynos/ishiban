"""Verify disposable remote-cache.sqlite3 isolation, schema constraints, and resets."""

import datetime as dt
import hashlib
import logging
import sqlite3
import typing as typ

import pytest
import sqlalchemy as sa
from diagnostic_assertions import assert_warning_contract
from sqlalchemy.exc import IntegrityError

from ishiban.storage.remote_cache import (
    MAX_MARKDOWN_BYTES,
    REMOTE_CACHE_FILENAME,
    RemoteCacheStore,
    truncate_utf8_bytes,
)
from ishiban.storage.remote_cache_clock import CacheClock
from ishiban.storage.remote_cache_schema import SCHEMA_VERSION
from ishiban.storage.store import Store

if typ.TYPE_CHECKING:
    import pathlib


_GITHUB = "https://api.github.com"


def _sha256(path: pathlib.Path) -> str:
    """Return hex SHA-256 digest for ``path``.

    Returns
    -------
    str
        Lowercase hexadecimal digest of the file bytes.
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_installation_and_repo(
    connection: sa.Connection,
    *,
    app_id: int = 6169224,
    repo: str = "leynos/ishiban",
    is_private: int = 0,
) -> None:
    """Insert one valid installation and repository parent row."""
    install_id = 191712288
    now = "2026-12-11T20:00:00Z"
    connection.execute(
        sa.text(
            "INSERT INTO github_app_installations "
            "(github_host, installation_id, app_id, account_login, account_type, "
            "repository_selection, permissions_json, is_suspended, fetched_at) "
            "VALUES ('github.com', :iid, :aid, 'leynos', 'User', 'all', '{}', 0, :now)"
        ),
        {"iid": install_id, "aid": app_id, "now": now},
    )
    connection.execute(
        sa.text(
            "INSERT INTO github_repositories "
            "(github_host, repository, installation_id, access_status, is_private, "
            "has_issues, fetched_at, last_accessed_at) "
            "VALUES ('github.com', :repo, :iid, 'accessible', :priv, 1, :now, :now)"
        ),
        {"repo": repo, "iid": install_id, "priv": is_private, "now": now},
    )


@pytest.mark.asyncio
async def test_deleting_cache_preserves_state_and_recreates_schema(
    tmp_path: pathlib.Path,
) -> None:
    """VER-001: Deleting XDG_CACHE_HOME leaves observatory state byte-identical."""
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    cache_dir = tmp_path / "cache"
    journal_db = state_dir / "observatory.sqlite3"
    store = Store(f"sqlite+aiosqlite:///{journal_db}", "ws-1")
    await store.initialize()
    await store.close()
    before_digest = _sha256(journal_db)

    cache = RemoteCacheStore(cache_dir)
    try:
        await cache.initialize()
        assert (cache_dir / REMOTE_CACHE_FILENAME).is_file(), (
            "Remote cache file must exist in XDG_CACHE_HOME/ishiban."
        )
        assert await cache.meta_value("schema_version") == str(SCHEMA_VERSION), (
            "Cache must record the current schema_version."
        )
    finally:
        await cache.close()

    for path in list(cache_dir.glob("*")):
        path.unlink()
    cache_dir.rmdir()

    reopened = RemoteCacheStore(cache_dir)
    try:
        await reopened.initialize()
        assert await reopened.meta_value("schema_version") == str(SCHEMA_VERSION), (
            "Reopened cache must recreate schema cleanly."
        )
    finally:
        await reopened.close()
    assert _sha256(journal_db) == before_digest, (
        "Deleting remote-cache.sqlite3 must never alter observatory.sqlite3."
    )


@pytest.mark.asyncio
async def test_corrupt_cache_resets_automatically_and_logs_redacted_warning(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """VER-001 negative control: corrupt SQLite header resets with fixed warning."""
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    db_path = cache_dir / REMOTE_CACHE_FILENAME
    db_path.write_bytes(b"not a valid sqlite database header" * 32)

    cache = RemoteCacheStore(cache_dir)
    with caplog.at_level(logging.WARNING, logger="ishiban.storage.remote_cache"):
        await cache.initialize()
    try:
        assert await cache.meta_value("schema_version") == str(SCHEMA_VERSION), (
            "Corrupt cache must be recreated at the current schema_version."
        )
    finally:
        await cache.close()

    messages = [record.getMessage() for record in caplog.records]
    assert "Remote cache reset category=storage" in messages, (
        "Corrupt cache recovery must emit the exact ADR 0011 storage warning."
    )


@pytest.mark.parametrize(
    ("bad_sql", "params"),
    [
        pytest.param(
            "INSERT INTO sync_watermarks "
            "(resource_kind, scope_key, fetched_at, expires_at, last_status) "
            "VALUES ('bogus_kind', 'k', '2026-12-11T00:00:00Z', "
            "'2026-12-11T01:00:00Z', 'ok')",
            {},
            id="invalid-watermark-resource-kind",
        ),
        pytest.param(
            "INSERT INTO github_repositories "
            "(github_host, repository, installation_id, access_status, is_private, "
            "has_issues, fetched_at, last_accessed_at) "
            "VALUES ('github.com', 'leynos/bad', NULL, 'accessible', 0, 1, "
            "'2026-12-11T00:00:00Z', '2026-12-11T00:00:00Z')",
            {},
            id="accessible-repo-requires-installation",
        ),
        pytest.param(
            "INSERT INTO github_issues "
            "(github_host, repository, issue_number, node_id, title, state, url, "
            "body_markdown, body_sha256, coderabbit_prompt_markdown, "
            "coderabbit_comment_id, created_at, "
            "updated_at, fetched_at, last_accessed_at) "
            "VALUES ('github.com', 'leynos/ishiban', "
            "1, 'I_1', 'T', 'open', 'https://x', "
            "'body', 'sha', 'prompt', NULL, '2026-12-11T00:00:00Z', "
            "'2026-12-11T00:00:00Z', '2026-12-11T00:00:00Z', '2026-12-11T00:00:00Z')",
            {},
            id="coderabbit-prompt-requires-comment-id",
        ),
        pytest.param(
            "INSERT INTO lody_projects "
            "(workspace_id, project_id, name, kind, fetched_at) "
            "VALUES ('ws-1', 'p1', 'proj', 'gitlab', '2026-12-11T00:00:00Z')",
            {},
            id="invalid-lody-project-kind",
        ),
    ],
)
@pytest.mark.asyncio
async def test_strict_schema_constraints_reject_malformed_rows(
    tmp_path: pathlib.Path,
    bad_sql: str,
    params: dict[str, object],
) -> None:
    """VER-002: Every STRICT/CHECK/FK constraint rejects invalid rows."""
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        async with cache.engine.begin() as conn:
            await conn.run_sync(_seed_installation_and_repo)
        with pytest.raises((IntegrityError, sqlite3.IntegrityError)):
            async with cache.engine.begin() as conn:
                await conn.execute(sa.text(bad_sql), params)
    finally:
        await cache.close()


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "identity",
    [(7777777, _GITHUB), (6169224, "https://github.example/api/v3")],
    ids=["app", "host"],
)
async def test_identity_change_purges_cached_private_repo_issues(
    tmp_path: pathlib.Path,
    identity: tuple[int, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GAP-006: Another App, or another host, never sees the old private issues."""
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        assert not await cache.ensure_github_app_id(6169224, _GITHUB), "Bind."
        async with cache.engine.begin() as conn:
            await conn.run_sync(
                _seed_installation_and_repo,
                repo="leynos/secret-repo",
                is_private=1,
            )
            now = "2026-12-11T20:00:00Z"
            await conn.execute(
                sa.text(
                    "INSERT INTO github_issues "
                    "(github_host, repository, issue_number, "
                    "node_id, title, state, url, "
                    "body_markdown, body_sha256, created_at, updated_at, fetched_at, "
                    "last_accessed_at) VALUES ('github.com', 'leynos/secret-repo', 9, "
                    "'I_9', 'Secret', 'open', "
                    "'https://github.com/leynos/secret-repo/issues/9', "
                    "'body', 'sha', :now, :now, :now, :now)"
                ),
                {"now": now},
            )
        caplog.set_level(logging.WARNING, logger="ishiban.storage.remote_cache")
        assert not await cache.ensure_github_app_id(6169224, _GITHUB), "Keep rows."
        assert not caplog.messages, "Report nothing while the identity stays."
        purged = await cache.ensure_github_app_id(*identity)
        assert purged is True, "A new identity must trigger a private-row purge."
        async with cache.engine.connect() as conn:
            remaining = await conn.scalar(
                sa.text(
                    "SELECT count(*) FROM github_issues "
                    "WHERE repository = 'leynos/secret-repo'"
                )
            )
        assert remaining == 0, "Private repo issues must vanish on a change."
        stored = [await cache.meta_value(k) for k in ("github_app_id", "github_host")]
        assert stored == [str(part) for part in identity], "Bind the new identity."
        assert_warning_contract(
            caplog,
            [
                (
                    "ishiban.storage.remote_cache",
                    "Remote cache purged reason=identity rows=1",
                )
            ],
            secrets=("secret-repo", *(str(part) for part in identity)),
        )
    finally:
        await cache.close()


def test_truncate_utf8_bytes_preserves_valid_utf8_boundaries() -> None:
    """Oversized bodies truncate on UTF-8 boundaries and flag truncation."""
    short_text, is_short_truncated = truncate_utf8_bytes("hello", max_bytes=16)
    assert (short_text, is_short_truncated) == ("hello", False), (
        "In-bound strings must pass through unmodified."
    )
    emoji = "🐇" * (MAX_MARKDOWN_BYTES // 2)
    clipped, was_truncated = truncate_utf8_bytes(emoji, max_bytes=MAX_MARKDOWN_BYTES)
    assert was_truncated is True, "Oversized UTF-8 text must report truncation."
    assert len(clipped.encode("utf-8")) <= MAX_MARKDOWN_BYTES, (
        "Truncated UTF-8 output must never exceed the byte bound."
    )
    assert clipped.endswith("🐇"), "Truncation must preserve complete code points."


@pytest.mark.asyncio
async def test_busy_cache_is_never_discarded(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Transient contention must not unlink an existing SQLite file."""
    cache = RemoteCacheStore(tmp_path)
    cache.db_path.write_bytes(b"existing data")

    def busy() -> None:
        """Simulate another SQLite writer holding the database.

        Raises
        ------
        sqlite3.OperationalError
            Always, before schema initialization.
        """
        message = "database is locked"
        raise sqlite3.OperationalError(message)

    monkeypatch.setattr(cache, "_open_and_apply_schema", busy)
    with pytest.raises(sqlite3.OperationalError):
        await cache.initialize()
    assert cache.db_path.read_bytes() == b"existing data", "Preserve a busy cache."


def test_default_clock_stamps_cache_rows_in_utc() -> None:
    """Cache timestamps keep the Z suffix that stored rows compare against."""
    before = dt.datetime.now(dt.UTC)
    stamp = CacheClock().now_iso()
    after = dt.datetime.now(dt.UTC)

    assert stamp.endswith("Z"), f"expected a Z suffix: {stamp!r}"
    parsed = dt.datetime.fromisoformat(stamp)
    assert parsed.utcoffset() == dt.timedelta(0), f"expected UTC: {stamp!r}"
    assert before <= parsed <= after, f"expected the current time: {stamp!r}"
