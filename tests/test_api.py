"""The read API serves a consistent cursor and immutable replay projections."""

import io
import pathlib
import sqlite3

import falcon
import pytest
from board_replay_support import replay_events
from falcon import testing
from PIL import IcoImagePlugin, Image, UnidentifiedImageError
from sqlalchemy.exc import OperationalError

from ishiban.api import create_app, parse_cursor
from ishiban.api_readers import ApiReaders
from ishiban.storage import Store

SRC_DIR = pathlib.Path(__file__).resolve().parents[1] / "src"


@pytest.mark.parametrize(
    ("header", "query", "expected"), [("12", "1", 12), (None, "4", 4), (None, None, 0)]
)
def test_browser_reconnect_cursor_takes_precedence(
    header: str | None, query: str | None, expected: int
) -> None:
    """The original EventSource URL must not rewind automatic reconnects."""
    assert parse_cursor(header, query) == expected, (
        "The browser reconnect header must override its original URL cursor."
    )


@pytest.mark.parametrize(
    "value", ["-1", "1.5", "1e2", "", "\uff19", "9223372036854775808"]
)
def test_invalid_cursor_is_an_explicit_client_error(value: str) -> None:
    """Malformed cursors never become an implicit start-from-zero request."""
    with pytest.raises(falcon.HTTPBadRequest):
        parse_cursor(value, None)


@pytest.mark.asyncio
async def test_snapshot_and_replay_share_the_same_committed_boundary(
    tmp_path: pathlib.Path,
) -> None:
    """A new source-health event is visible after the prior snapshot cursor."""
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'journal.sqlite3'}", "workspace")
    await store.initialize()
    generation = await store.begin_generation()
    app = create_app(store)
    async with testing.ASGIConductor(app) as conductor:
        snapshot = await conductor.simulate_get("/api/v1/snapshot")
        assert snapshot.status_code == 200, (
            "A migrated journal must expose a readable snapshot."
        )
        baseline = snapshot.json["cursor"]
        await store.health("following", generation)
        stream = replay_events(store).tail(baseline)
        event = await anext(stream)
        assert event.event == "source", (
            "Collector health updates must use their own source event category."
        )
        assert event.event_id is not None, (
            "Every replay event needs a resumable local journal ID."
        )
        assert int(event.event_id) > baseline, (
            "A post-snapshot update must have a newer local cursor."
        )
        await stream.aclose()
        missing = await conductor.simulate_get("/api/v1/sessions/missing")
        assert missing.status_code == 404, (
            "Missing session identities must remain an explicit not-found response."
        )
        invalid = await conductor.simulate_get("/api/v1/events?after=-1")
        assert invalid.status_code == 400, (
            "Malformed replay cursors must be rejected instead of rewinding."
        )
        assert (await conductor.simulate_get("/ready")).status_code == 200, (
            "Readiness must succeed for a readable migrated database."
        )


@pytest.mark.asyncio
async def test_readiness_fails_when_the_store_read_fails_but_liveness_survives(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed journal read makes readiness fail without hiding process liveness."""
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'unreadable.sqlite3'}", "workspace")
    await store.initialize()
    original_events = store.events

    async def failed_read(after: int, limit: int = 100) -> list[dict[str, object]]:
        """Model the store's database-read failure at the readiness boundary.

        Raises
        ------
        OperationalError
            The database cannot satisfy the readiness query.
        """
        assert (after, limit) == (0, 1), "Readiness must perform its bounded read."
        await original_events(after, limit)
        raise OperationalError("read", {}, sqlite3.OperationalError())

    monkeypatch.setattr(store, "events", failed_read)
    try:
        async with testing.ASGIConductor(create_app(store)) as conductor:
            readiness = await conductor.simulate_get("/ready")
            liveness = await conductor.simulate_get("/health")
            assert readiness.status_code >= 500, (
                "An unreadable journal must not report a ready API."
            )
            assert liveness.status_code == 200, (
                "Database failure must not make process liveness fail."
            )
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_disconnected_collector_does_not_fail_database_readiness(
    tmp_path: pathlib.Path,
) -> None:
    """Readiness reports the migrated database independently of source health."""
    store = Store(
        f"sqlite+aiosqlite:///{tmp_path / 'disconnected.sqlite3'}", "workspace"
    )
    await store.initialize()
    try:
        generation = await store.begin_generation()
        await store.health("disconnected", generation)
        async with testing.ASGIConductor(create_app(store)) as conductor:
            snapshot = await conductor.simulate_get("/api/v1/snapshot")
            assert snapshot.json["collector"]["state"] == "disconnected", (
                "The readiness scenario must retain disconnected source health."
            )
            readiness = await conductor.simulate_get("/ready")
            assert readiness.status_code == 200, (
                "A readable database remains ready while Lody is disconnected."
            )
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_sse_open_does_not_materialize_a_snapshot(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening SSE reads its cursor without decoding every session projection."""
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'stream.sqlite3'}", "workspace")
    await store.initialize()
    generation = await store.begin_generation()
    baseline = (await store.health("following", generation)).cursor

    async def unexpected_snapshot() -> dict[str, object]:
        """Reject full projection reads while preserving an async store boundary.

        Raises
        ------
        AssertionError
            If SSE initialization requests a full workspace snapshot.
        """
        await store.current_cursor()
        raise AssertionError

    monkeypatch.setattr(store, "snapshot", unexpected_snapshot)
    stream = replay_events(store).tail(baseline - 1)
    try:
        event = await anext(stream)
        assert event.event_id == str(baseline), (
            "SSE must replay the event after the requested cursor."
        )
    finally:
        await stream.aclose()
        await store.close()


@pytest.mark.asyncio
async def test_current_cursor_is_read_from_sql_for_its_workspace(
    tmp_path: pathlib.Path,
) -> None:
    """The cursor query returns the bound workspace maximum from SQLite."""
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'cursors.sqlite3'}"
    first = Store(database_url, "first-workspace")
    second = Store(database_url, "second-workspace")
    await first.initialize()
    await second.initialize()
    try:
        await first.begin_generation()
        first_cursor = await first.current_cursor()
        await second.begin_generation()
        second_cursor = await second.current_cursor()

        assert second_cursor > first_cursor, (
            "SQLite must assign increasing IDs across workspace journal rows."
        )
        assert await first.current_cursor() == first_cursor, (
            "A workspace cursor must not include another workspace's event IDs."
        )
        assert await second.current_cursor() == second_cursor, (
            "The SQL cursor must be scoped to the store's workspace."
        )
    finally:
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_separate_api_reader_opens_existing_schema_without_journal_writes(
    tmp_path: pathlib.Path,
) -> None:
    """A separately started API must open the collector-created database."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'separate.sqlite3'}"
    writer = Store(url, "workspace")
    await writer.initialize()
    await writer.begin_generation()
    before = await writer.snapshot()
    reader = Store(url, "workspace")
    async with testing.ASGIConductor(create_app(reader)) as conductor:
        snapshot = await conductor.simulate_get("/api/v1/snapshot")
        assert snapshot.status_code == 200, (
            "A fresh API process must open an already migrated database."
        )
        assert snapshot.json["cursor"] == before["cursor"], (
            "Opening the read API must not append journal events."
        )
    await writer.close()


@pytest.mark.asyncio
async def test_browser_assets_are_not_reused_after_a_local_rebuild(
    tmp_path: pathlib.Path,
) -> None:
    """Unversioned spike assets must not remain in the browser's heuristic cache."""
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index.html").write_text("<main>Ishiban fixture</main>", encoding="utf-8")
    (assets / "app.js").write_text("console.info('fixture');", encoding="utf-8")
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'assets.sqlite3'}", "workspace")
    await store.initialize()
    async with testing.ASGIConductor(create_app(store, assets)) as conductor:
        for path in ("/", "/app.js"):
            response = await conductor.simulate_get(path)
            assert response.status_code == 200, "Local assets must be served."
            assert response.headers.get("cache-control") == "no-store", (
                "Unversioned browser assets must be fetched again after a rebuild."
            )


@pytest.mark.asyncio
async def test_future_cursor_emits_one_reset_and_ends_the_stream(
    tmp_path: pathlib.Path,
) -> None:
    """A cursor from a replaced journal must trigger a fresh client snapshot."""
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'reset.sqlite3'}", "workspace")
    await store.initialize()
    try:
        stream = replay_events(store).tail(1)
        reset = await anext(stream)
        assert reset.event == "reset_required", (
            "A future cursor must produce a reset rather than wait indefinitely."
        )
        with pytest.raises(StopAsyncIteration):
            await anext(stream)
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_snapshot_exposes_configured_workspace_slug_for_navigation(
    tmp_path: pathlib.Path,
) -> None:
    """The routing slug is public navigation metadata, separate from workspace ID."""
    store = Store(
        f"sqlite+aiosqlite:///{tmp_path / 'navigation.sqlite3'}", "workspace-id"
    )
    await store.initialize()
    app = create_app(store, sources=ApiReaders(workspace_slug="leynos"))
    async with testing.ASGIConductor(app) as conductor:
        response = await conductor.simulate_get("/api/v1/snapshot")
        assert response.json["workspaceSlug"] == "leynos", (
            "Navigation must use the configured workspace slug."
        )
        assert response.json["workspaceId"] == "workspace-id", (
            "The durable workspace identity must remain independent of routing."
        )


@pytest.mark.asyncio
async def test_static_ui_serves_ico_and_png_favicons(
    tmp_path: pathlib.Path,
) -> None:
    """Built static assets expose fully decodable favicons referenced by HTML."""
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'favicon.sqlite3'}", "ws-icon")
    await store.initialize()
    app = create_app(store, assets=SRC_DIR)
    async with testing.ASGIConductor(app) as conductor:
        html = await conductor.simulate_get("/")
        assert html.status_code == 200, "Root static route must serve index.html."
        assert 'href="/favicon.ico"' in html.text, (
            "index.html must declare the ICO favicon link."
        )
        assert 'href="/favicon.png"' in html.text, (
            "index.html must declare the PNG favicon link."
        )

        png = await conductor.simulate_get("/favicon.png")
        assert png.status_code == 200, "GET /favicon.png must succeed."
        assert png.content.startswith(b"\x89PNG\r\n\x1a\n"), (
            "GET /favicon.png must return a PNG signature."
        )
        with Image.open(io.BytesIO(png.content)) as image:
            assert image.format == "PNG", "The PNG route must contain a PNG image."
            assert image.size == (180, 180), "The PNG favicon must be 180 by 180."
            image.load()

        with pytest.raises(UnidentifiedImageError):
            Image.open(io.BytesIO(png.content[:8]))

        ico = await conductor.simulate_get("/favicon.ico")
        assert ico.status_code == 200, "GET /favicon.ico must succeed."
        assert ico.content.startswith(b"\x00\x00\x01\x00"), (
            "GET /favicon.ico must return an ICO signature."
        )
        icon = IcoImagePlugin.IcoFile(io.BytesIO(ico.content))
        expected_sizes = {(16, 16), (32, 32), (48, 48)}
        assert icon.sizes() == expected_sizes, (
            "The ICO favicon must contain the three browser icon sizes."
        )
        for size in expected_sizes:
            image = icon.getimage(size)
            assert image.size == size, "Each ICO entry must decode at its own size."
            image.load()

        rabbit = await conductor.simulate_get("/coderabbit-rabbit.svg")
        assert rabbit.status_code == 200, "GET /coderabbit-rabbit.svg must succeed."
        assert (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
            in rabbit.text
        ), "Rabbit asset must be the Noto Emoji 18.0 128x128 SVG."
        assert '<path fill="#173f35" ' in rabbit.text, (
            "Rabbit asset must use the monochrome pine outline."
        )
