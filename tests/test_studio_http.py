"""Check the Studio's read-only HTTP contract through a real Uvicorn listener."""

import asyncio
import socket
import typing as typ

import httpx2
import pytest
import studio_support
import uvicorn

from ishiban import api
from ishiban.storage import Store
from ishiban.studio_lody import StudioLodyReader

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox

_ROUTES = (
    "repositories",
    "issues?repo=leynos/ishiban",
    "issue?repo=leynos/ishiban&number=104",
    "lody-catalogues",
)


@pytest.mark.asyncio
async def test_studio_over_http(tmp_path: pathlib.Path, cmd_mox: CmdMox) -> None:
    """All four routes serve uncached HTTP responses and refuse writes."""
    studio_support.stub_lody_catalogues(cmd_mox)
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'board.sqlite3'}", "ws-1")
    await store.initialize()
    config = api.AppConfig(
        workspace_slug="leynos",
        studio_service=studio_support.studio_service(
            tmp_path / "cache", StudioLodyReader()
        ),
    )
    server = uvicorn.Server(
        uvicorn.Config(api.create_app(store, config), log_config=None)
    )
    try:
        # Listen before scheduling Uvicorn so connections can queue during startup.
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
            async with asyncio.timeout(45), asyncio.TaskGroup() as tasks:
                tasks.create_task(server.serve(sockets=[listener]))
                try:
                    await _check_routes(port)
                    assert not server.should_exit, (
                        "Serving Studio requests must leave the worker running."
                    )
                finally:
                    server.should_exit = True
    finally:
        await store.close()


async def _check_routes(port: int) -> None:
    """Exercise the served routes in dependency order, starting with access."""
    async with httpx2.AsyncClient(
        base_url=f"http://127.0.0.1:{port}/api/v1/studio/",
        trust_env=False,
        timeout=15,
    ) as client:
        for route in _ROUTES:
            response = await client.get(route)
            assert response.status_code == 200, f"GET {route} must succeed."
            assert response.headers["cache-control"] == "no-store", (
                f"Browsers must never cache {route}."
            )
            refusal = await client.post(route, json={})
            assert refusal.status_code == 405, f"POST {route} must be refused."
