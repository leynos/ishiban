"""Translate operational failures for the collector and owner-scoped reads.

The general Store API still exposes SQLAlchemy errors to its existing callers.
Collector workers use storage_call to apply their retry policy. SessionReads
uses it around generation and projection checks to return an unavailable
member without depending on SQLAlchemy exceptions.
"""

import typing as typ

from sqlalchemy.exc import OperationalError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_STORAGE_MESSAGE = "Storage operation unavailable."


class StorageUnavailableError(Exception):
    """A storage operation failed with a retryable database error."""


async def storage_call[Result](operation: cabc.Awaitable[Result]) -> Result:
    """Await one store call and translate a retryable database failure.

    For example, ``await storage_call(store.begin_generation())`` raises
    ``StorageUnavailableError`` when SQLAlchemy reports an operational failure;
    cancellation and unrelated exceptions retain their original types.

    Returns
    -------
    Result
        The store operation's unchanged result.

    Raises
    ------
    StorageUnavailableError
        If SQLAlchemy reports an operational failure.
    """
    try:
        return await operation
    except OperationalError as error:
        raise StorageUnavailableError(_STORAGE_MESSAGE) from error
