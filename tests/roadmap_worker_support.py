"""Scripted Studio and storage failures for the collector and plan tests."""

import sqlite3
import typing as typ
from unittest import mock

from sqlalchemy import exc as sa_exc

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.repository_access import LinkedRepositories


def storage_error(code: int) -> sa_exc.DatabaseError:
    """Report one SQLite result code as SQLAlchemy does.

    Returns
    -------
    sqlalchemy.exc.DatabaseError
        For example, ``SQLITE_CORRUPT`` for a damaged page.
    """
    original = sqlite3.DatabaseError("private detail")
    original.sqlite_errorcode = code
    return sa_exc.DatabaseError("SELECT 1", {}, original)


def scripted_studio(
    discover: cabc.Callable[[], cabc.Awaitable[LinkedRepositories]],
) -> mock.Mock:
    """Answer discovery from a script, and swap the engine on a rebuild.

    Returns
    -------
    unittest.mock.Mock
        A Studio that is already open, for example with an ``AsyncMock``.
    """
    cache = mock.Mock(engine=object())
    cache.is_open_on.side_effect = lambda engine: engine is cache.engine

    def rebuild(_damaged: object) -> None:
        """Open a new file, so that the previous engine is no longer current."""
        cache.engine = object()

    return mock.Mock(
        cache=cache,
        close=mock.AsyncMock(),
        discover_repositories=discover,
        initialize=mock.AsyncMock(),
        rebuild_cache=mock.AsyncMock(side_effect=rebuild),
    )
