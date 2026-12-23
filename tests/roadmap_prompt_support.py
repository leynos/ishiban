"""Serve the roadmap prompt resource over disposable storage."""

import contextlib
import typing as typ

from falcon import testing

from ishiban.api import AppConfig, create_app
from ishiban.storage import Store

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib


@contextlib.asynccontextmanager
async def prompt_client(
    directory: pathlib.Path, config: AppConfig | None = None
) -> cabc.AsyncIterator[testing.ASGIConductor]:
    """Run one application whose prompt bank lives in ``directory`` by default.

    Yields
    ------
    testing.ASGIConductor
        A client for one application lifespan.
    """
    async with contextlib.AsyncExitStack() as stack:
        store = Store(f"sqlite+aiosqlite:///{directory / 'db'}", "w")
        stack.push_async_callback(store.close)
        await store.initialize()
        app = create_app(store, config or AppConfig(config_directory=directory))
        yield await stack.enter_async_context(testing.ASGIConductor(app))
