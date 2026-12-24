"""Verify disposable remote-cache.sqlite3 isolation, schema constraints, and resets."""

import datetime as dt
import hashlib
import json
import logging
import sqlite3
import typing as typ
from pathlib import Path

import pytest
import pytest_asyncio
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
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection


_GITHUB = "https://api.github.com"


def _sha256(path: Path) -> str:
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
    tmp_path: Path,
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
    tmp_path: Path,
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


_FIXTURES = Path(__file__).parent / "fixtures"
_ROWS: dict[str, dict[str, int | str | None]] = json.loads(
    (_FIXTURES / "remote-cache-witnesses.json").read_text(encoding="utf-8")
)
_TABLES = {
    name: sa.table(name, *(sa.column(key) for key in row))
    for name, row in _ROWS.items()
}


@pytest_asyncio.fixture
async def populated_cache(
    tmp_path: Path,
) -> cabc.AsyncIterator[AsyncConnection]:
    """Provide a valid witness for each constraint, with parents inserted first.

    Yields
    ------
    AsyncConnection
        One transaction isolated from other tests.
    """
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        async with cache.engine.begin() as conn:
            for name, row in _ROWS.items():
                await conn.execute(_TABLES[name].insert(), row)
            yield conn
    finally:
        await cache.close()


@pytest.mark.parametrize("name", _ROWS)
@pytest.mark.asyncio
async def test_strict_column_constraints(
    populated_cache: AsyncConnection, name: str
) -> None:
    """BLOBs cannot be losslessly coerced to either TEXT or INTEGER."""
    table = _TABLES[name]
    for column, value in _ROWS[name].items():
        kind = "INTEGER" if isinstance(value, int) else "TEXT"
        with pytest.raises(IntegrityError, match=f"cannot store BLOB value in {kind}"):
            await populated_cache.execute(table.update().values({column: b"x"}))


# Other nullable columns already have NULL witnesses in the fixture.
_OPTIONAL = {
    "sync_watermarks": {"last_error_category"},
    "github_app_installations": {"rest_remaining", "graphql_remaining"},
    "github_repositories": {"installation_id", "github_repo_id"},
    "github_issues": {"coderabbit_comment_id", "coderabbit_prompt_markdown"},
}


@pytest.mark.parametrize("name", _ROWS)
@pytest.mark.asyncio
async def test_not_null_constraints(
    populated_cache: AsyncConnection, name: str
) -> None:
    """Every required column rejects NULL even when it has a default."""
    for column, value in _ROWS[name].items():
        if value is None or column in _OPTIONAL.get(name, set()):
            continue
        with pytest.raises(IntegrityError, match="NOT NULL constraint failed"):
            await populated_cache.execute(_TABLES[name].update().values({column: None}))


_CHECKS = json.loads(
    (_FIXTURES / "remote-cache-checks.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize(
    ("constraint", "change"),
    [
        *(("CHECK", tuple(case)) for case in _CHECKS),
        ("FOREIGN KEY", ("github_repositories", "installation_id", 2)),
        ("FOREIGN KEY", ("workspace_repositories", "repository", "owner/missing")),
        ("FOREIGN KEY", ("github_issues", "repository", "owner/missing")),
        ("FOREIGN KEY", ("github_issue_comments", "issue_number", 2)),
    ],
)
@pytest.mark.asyncio
async def test_update_constraints(
    populated_cache: AsyncConnection,
    constraint: str,
    change: tuple[str, str, int | str | None],
) -> None:
    """VER-002: a foreign-key error must not mask a missing CHECK or vice versa."""
    name, column, invalid = change
    with pytest.raises(IntegrityError, match=f"{constraint} constraint failed"):
        await populated_cache.execute(_TABLES[name].update().values({column: invalid}))


@pytest.mark.parametrize("name", _ROWS)
@pytest.mark.asyncio
async def test_primary_key_constraints(
    populated_cache: AsyncConnection, name: str
) -> None:
    """Change each alternate key so that only the primary key collides."""
    overrides = {
        "github_app_installations": {"account_login": "other"},
        "github_issues": {"node_id": "I_2"},
    }
    duplicate = _ROWS[name] | overrides.get(name, {})
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        await populated_cache.execute(_TABLES[name].insert(), duplicate)


@pytest.mark.parametrize(
    ("name", "column"),
    [
        ("github_app_installations", "installation_id"),
        ("github_issues", "issue_number"),
    ],
)
@pytest.mark.asyncio
async def test_unique_constraints(
    populated_cache: AsyncConnection, name: str, column: str
) -> None:
    """A different primary key cannot reuse an account or issue node."""
    duplicate = _ROWS[name] | {column: 2}
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        await populated_cache.execute(_TABLES[name].insert(), duplicate)


@pytest.mark.asyncio
async def test_delete_constraints(populated_cache: AsyncConnection) -> None:
    """Restrict installation removal until repository removal cascades."""
    installations = _TABLES["github_app_installations"]
    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
        await populated_cache.execute(installations.delete())
    await populated_cache.execute(_TABLES["github_repositories"].delete())
    for name in ("workspace_repositories", "github_issues", "github_issue_comments"):
        count = await populated_cache.scalar(
            sa.select(sa.func.count()).select_from(_TABLES[name])
        )
        assert count == 0, f"Repository deletion must cascade to {name}."
    await populated_cache.execute(installations.delete())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "identity",
    [(7777777, _GITHUB), (6169224, "https://github.example/api/v3")],
    ids=["app", "host"],
)
async def test_identity_change_purges_cached_private_repo_issues(
    tmp_path: Path,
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
