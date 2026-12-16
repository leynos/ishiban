"""Behavioural scenarios for the read-only GitHub Issue-to-Prompt Studio API."""

import asyncio
import dataclasses as dc
import logging
import pathlib
import typing as typ

import httpx2
import pytest
from diagnostic_assertions import LOGGER_PREFIX, is_allowed_warning
from falcon import testing
from pytest_bdd import given, scenarios, then, when
from simulated_github import simulated_app, simulated_transport
from studio_support import LEAK_MARKER, linked_reader, studio_service

from ishiban.api import AppConfig, create_app
from ishiban.storage import Store
from ishiban.storage.remote_cache import REMOTE_CACHE_FILENAME, RemoteCacheStore
from ishiban.storage.remote_cache_schema import SCHEMA_VERSION
from ishiban.studio_github import read_cached_issue_detail
from ishiban.studio_service import StudioService, StudioServiceConfig

if typ.TYPE_CHECKING:
    import collections.abc as cabc

scenarios("features/issue_studio.feature")

_WS = "ws-bdd"
_NOW = "2026-12-11T21:20:00Z"


@dc.dataclass(slots=True)
class _StudioScenario:
    """Mutable state carried across pytest-bdd steps."""

    tmp_path: pathlib.Path
    endpoint: str
    rate_limited: bool = False
    journal_bytes: bytes = b""
    repositories: tuple[str, ...] = ()
    before_cursor: int = 0
    after_cursor: int = 0
    status_code: int = 0
    body: dict[str, typ.Any] = dc.field(default_factory=dict)
    detail: dict[str, typ.Any] = dc.field(default_factory=dict)
    cache_path: pathlib.Path | None = None
    log_records: list[logging.LogRecord] = dc.field(default_factory=list)


def _run_async[T](coro: cabc.Coroutine[object, object, T]) -> T:
    """Execute one coroutine synchronously inside a pytest-bdd step.

    Returns
    -------
    T
        Result produced by ``coro``.
    """
    return asyncio.run(coro)


@pytest.fixture
def studio_endpoint(tmp_path: pathlib.Path) -> cabc.Iterator[str]:
    """Serve a single installation across the cold and warm workers.

    Yields
    ------
    str
        URL shared by both workers.
    """
    with simulated_app(tmp_path, {"leynos": 101}) as endpoint:
        yield endpoint


@given(
    "an isolated observatory state, config, and cache directory",
    target_fixture="ctx",
)
def isolated_directories(
    tmp_path: pathlib.Path, studio_endpoint: str
) -> _StudioScenario:
    """Create isolated XDG roots for one BDD scenario.

    Returns
    -------
    _StudioScenario
        Fresh scenario state container.
    """
    root = pathlib.Path(tmp_path, "studio")
    root.mkdir()
    return _StudioScenario(tmp_path=root, endpoint=studio_endpoint)


@given(
    'the GitHub App installation serves repository "leynos/ishiban" '
    "with an open issue and CodeRabbit combined prompt"
)
def github_app_ready(ctx: _StudioScenario) -> None:
    """Keep default healthy mocked GitHub App responses active."""
    ctx.rate_limited = False


@given('cached issues already exist for "leynos/ishiban"')
def seed_warm_cache(ctx: _StudioScenario) -> None:
    """Populate the remote cache with one warm issue before fault injection."""

    async def _seed() -> None:
        """Seed one linked repository and warm issue into the remote cache."""
        service = StudioService(
            StudioServiceConfig(
                workspace_id=_WS,
                workspace_slug="leynos",
                cache_directory=ctx.tmp_path / "cache",
                transport_factory=lambda: simulated_transport(ctx.endpoint),
                lody_reader=linked_reader("leynos/ishiban"),
            )
        )
        try:
            await service.get_issues(repository="leynos/ishiban", force_refresh=True)
        finally:
            await service.close()

    _run_async(_seed())


@given("the GitHub App transport returns a primary rate limit refusal on refresh")
def enable_rate_limit(ctx: _StudioScenario) -> None:
    """Switch the mocked GitHub App transport to return HTTP 429."""
    with httpx2.Client(base_url=ctx.endpoint, trust_env=False) as client:
        response = client.post("/_simulation/limit")
        assert response.status_code == 204, "Enable the simulated rate limit."
    ctx.rate_limited = True


async def _scenario_client(ctx: _StudioScenario) -> testing.ASGIConductor:
    """Build a fresh ASGI worker for a cold read or warm rate-limit scenario.

    Returns
    -------
    testing.ASGIConductor
        Client owning the worker lifespan.
    """
    store = Store(f"sqlite+aiosqlite:///{ctx.tmp_path / 'observatory.sqlite3'}", _WS)
    await store.initialize()
    ctx.before_cursor = int(str((await store.snapshot())["cursor"]))
    service = StudioService(
        StudioServiceConfig(
            workspace_id=_WS,
            workspace_slug="leynos",
            cache_directory=ctx.tmp_path / "cache",
            transport_factory=lambda: simulated_transport(ctx.endpoint),
            lody_reader=linked_reader("leynos/ishiban"),
        )
    )
    app = create_app(
        store,
        AppConfig(
            workspace_slug="leynos",
            cache_directory=ctx.tmp_path / "cache",
            studio_service=service,
        ),
    )
    return testing.ASGIConductor(app)


@when('the studio requests issues for "leynos/ishiban" and opens the issue detail')
def fetch_issues_and_detail(
    ctx: _StudioScenario, caplog: pytest.LogCaptureFixture
) -> None:
    """Call GET /api/v1/studio/issues and GET /api/v1/studio/issue."""

    async def _run() -> None:
        """Execute both Studio API requests against an isolated Store."""
        async with await _scenario_client(ctx) as client:
            issues_resp = await client.get("/api/v1/studio/issues?repo=leynos/ishiban")
            detail_resp = await client.get(
                "/api/v1/studio/issue?repo=leynos/ishiban&number=104"
            )
            ctx.status_code = detail_resp.status_code
            ctx.body = issues_resp.json
            ctx.detail = detail_resp.json
        verify_store = Store(
            f"sqlite+aiosqlite:///{ctx.tmp_path / 'observatory.sqlite3'}", _WS
        )
        await verify_store.initialize(migrate=False)
        ctx.after_cursor = int(str((await verify_store.snapshot())["cursor"]))
        await verify_store.close()
        ctx.cache_path = ctx.tmp_path / "cache" / "remote-cache.sqlite3"

    assert isinstance(caplog, pytest.LogCaptureFixture), "Capture Studio warnings."
    with caplog.at_level(logging.WARNING):
        _run_async(_run())
    ctx.log_records = list(caplog.records)


@when('the studio forces an issue refresh for "leynos/ishiban"')
def force_refresh_issues(
    ctx: _StudioScenario, caplog: pytest.LogCaptureFixture
) -> None:
    """Call GET /api/v1/studio/issues?repo=leynos/ishiban&refresh=1."""

    async def _run() -> None:
        """Execute the forced refresh against a rate-limited transport."""
        async with await _scenario_client(ctx) as client:
            resp = await client.get(
                "/api/v1/studio/issues?repo=leynos/ishiban&refresh=1"
            )
            ctx.status_code = resp.status_code
            ctx.body = resp.json

    with caplog.at_level(logging.WARNING):
        _run_async(_run())
    ctx.log_records = list(caplog.records)


@then("the API returns the cached issue with extracted CodeRabbit prompt markdown")
def verify_extracted_prompt(ctx: _StudioScenario) -> None:
    """Confirm HTTP 200 and extracted CodeRabbit combined prompt."""
    assert ctx.status_code == 200, "Detail request must return HTTP 200."
    assert ctx.detail["issue"]["coderabbitPromptMarkdown"] == "Ship Studio step 1.", (
        "Extracted CodeRabbit prompt must be present in the detail response."
    )


@then("the observation journal cursor remains unchanged")
def verify_cursor_unchanged(ctx: _StudioScenario) -> None:
    """Confirm read-only Studio routes never advance observatory cursor."""
    assert ctx.after_cursor == ctx.before_cursor, (
        "Studio requests must never modify observatory.sqlite3."
    )


def _assert_records_allowed(records: list[logging.LogRecord]) -> None:
    """Confirm every captured Ishiban warning obeys ADR 0011 without traces."""
    for record in records:
        assert record.exc_info is None, "Warnings must not include tracebacks."
        assert LEAK_MARKER not in record.getMessage(), (
            "Warnings must never expose installation tokens."
        )
        if record.name.startswith(LOGGER_PREFIX):
            assert is_allowed_warning(record.name, record.getMessage()), (
                f"Unlisted warning from {record.name}: {record.getMessage()}"
            )


@then("no private key or installation token bytes appear in the cache database or logs")
def verify_zero_secrets(ctx: _StudioScenario) -> None:
    """Confirm cache file and logs contain zero key/token secrets."""
    assert ctx.cache_path is not None, "Cache database path must be recorded."
    raw = ctx.cache_path.read_bytes()
    assert LEAK_MARKER.encode() not in raw, (
        "Installation tokens must stay out of SQLite."
    )
    assert b"BEGIN RSA" not in raw, "Private keys must stay out of SQLite."
    _assert_records_allowed(ctx.log_records)


@then(
    'the API returns HTTP 200 with freshness "stale" and error category "rate_limited"'
)
def verify_stale_rate_limited(ctx: _StudioScenario) -> None:
    """Confirm stale-while-error returns HTTP 200 with redacted category."""
    assert ctx.status_code == 200, "Warm cache must return HTTP 200 on rate limit."
    assert ctx.body["freshness"] == "stale", (
        "Warm fallback must report stale freshness."
    )
    assert ctx.body["errorCategory"] == "rate_limited", (
        "Rate-limit error must report fixed category."
    )
    _assert_records_allowed(ctx.log_records)


@then("the cached issue list remains intact")
def verify_cached_issues_intact(ctx: _StudioScenario) -> None:
    """Confirm cached issue entries survive an upstream refresh refusal."""
    assert len(ctx.body["issues"]) == 1, "Cached issue list must remain intact."


@given("two linked repositories with the App installed only on leynos")
def link_repositories(ctx: _StudioScenario) -> None:
    """Use the scripted installation for leynos and a second, unrelated owner."""
    ctx.repositories = ("leynos/ishiban", "external-org/private-tool")


@when("the studio refreshes repositories")
def refresh_repositories(ctx: _StudioScenario) -> None:
    """Read both links through the same installation sync."""

    async def _refresh() -> None:
        """Close the worker even when installation discovery fails."""
        service = studio_service(
            ctx.tmp_path / "cache", linked_reader(*ctx.repositories)
        )
        try:
            ctx.body = (await service.get_repositories(force_refresh=True)).payload
        finally:
            await service.close()

    _run_async(_refresh())


@then("only the external repository reports not_installed")
def check_installations(ctx: _StudioScenario) -> None:
    """Check both statuses so dropping an inaccessible link cannot pass."""
    assert {r["repository"]: r["accessStatus"] for r in ctx.body["repositories"]} == {
        "leynos/ishiban": "accessible",
        "external-org/private-tool": "not_installed",
    }, "An absent installation must affect only its own repository."


@given("App 6169224 has cached a private issue")
def cache_private_issue(ctx: _StudioScenario) -> None:
    """Prove that a private row exists before switching identities."""

    async def _warm() -> None:
        """Warm a real cache through the scripted App transport."""
        reader = linked_reader("leynos/ishiban", is_private=True)
        service = studio_service(ctx.tmp_path / "cache", reader)
        try:
            await service.get_issues(repository="leynos/ishiban", force_refresh=True)
            assert await service.cache.meta_value("github_app_id") == "6169224", (
                "Bind the original App."
            )
            assert await read_cached_issue_detail(
                service.cache, "leynos/ishiban", 104
            ), "Seed the private issue."
        finally:
            await service.close()

    _run_async(_warm())


@when("the cache binds to App 7777777 on the same host")
def switch_app(ctx: _StudioScenario) -> None:
    """Change just the App identity without refreshing the issues."""

    async def _switch() -> None:
        """Inspect the cache before any new network read."""
        cache = RemoteCacheStore(ctx.tmp_path / "cache")
        await cache.initialize()
        try:
            host = await cache.meta_value("github_host")
            assert host, "The original App must have bound its host."
            await cache.ensure_github_app_id(7777777, host)
            ctx.body["issue"] = await read_cached_issue_detail(
                cache, "leynos/ishiban", 104
            )
            ctx.body["app"] = await cache.meta_value("github_app_id")
        finally:
            await cache.close()

    _run_async(_switch())


@then("the previous private issue is absent before any new fetch")
def check_purge(ctx: _StudioScenario) -> None:
    """Require both the replacement identity and immediate removal."""
    assert ctx.body == {"app": "7777777", "issue": None}, "Never expose the old issue."


@given("a valid journal and a corrupt remote cache")
def damage_cache(ctx: _StudioScenario) -> None:
    """Close the journal before taking its byte snapshot."""
    journal = ctx.tmp_path / "observatory.sqlite3"
    store = Store(f"sqlite+aiosqlite:///{journal}", _WS)
    _run_async(store.initialize())
    _run_async(store.close())
    ctx.journal_bytes = journal.read_bytes()
    cache = ctx.tmp_path / "cache"
    cache.mkdir()
    (cache / REMOTE_CACHE_FILENAME).write_bytes(b"invalid SQLite header" * 32)


@when("the studio initializes its remote cache")
def recover_cache(ctx: _StudioScenario, caplog: pytest.LogCaptureFixture) -> None:
    """Start a worker against the damaged file and capture the recovery notice."""

    async def _recover() -> None:
        """Read the schema marker from the replacement database."""
        service = studio_service(
            ctx.tmp_path / "cache", linked_reader("leynos/ishiban")
        )
        try:
            await service.initialize()
            ctx.body["version"] = await service.cache.meta_value("schema_version")
        finally:
            await service.close()

    with caplog.at_level(logging.WARNING):
        _run_async(_recover())


@then("the cache resets with a storage warning")
def check_reset(ctx: _StudioScenario, caplog: pytest.LogCaptureFixture) -> None:
    """Require a usable cache and the exact diagnostic."""
    assert ctx.body["version"] == str(SCHEMA_VERSION), "Recreate the current schema."
    assert "Remote cache reset category=storage" in caplog.messages, "Report recovery."


@then("the journal remains byte-identical")
def check_journal(ctx: _StudioScenario) -> None:
    """Compare the whole journal, including its SQLite header."""
    assert (ctx.tmp_path / "observatory.sqlite3").read_bytes() == ctx.journal_bytes, (
        "Only the disposable cache may change."
    )
