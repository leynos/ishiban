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

from ishiban.api import AppConfig, create_app
from ishiban.storage import Store
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink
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
            )
        )
        await service.initialize()
        try:
            await replace_workspace_repositories(
                service.cache,
                _WS,
                [CachedWorkspaceRepoLink("leynos/ishiban", 1, is_private=False)],
                _NOW,
            )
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
        )
    )
    if not ctx.rate_limited:
        await service.initialize()
        await replace_workspace_repositories(
            service.cache,
            _WS,
            [CachedWorkspaceRepoLink("leynos/ishiban", 1, is_private=False)],
            _NOW,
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
        assert "ghs_bdd_secret_" not in record.getMessage(), (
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
    assert b"ghs_bdd_secret_" not in raw, "Installation tokens must stay out of SQLite."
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
