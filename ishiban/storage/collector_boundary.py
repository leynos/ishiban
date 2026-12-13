"""Translate collector-only storage calls into a neutral failure contract.

The general Store API still exposes SQLAlchemy errors to its existing callers.
The collector uses this boundary for calls whose retry policy must not depend
on a storage framework type.
"""

import typing as typ

from sqlalchemy.exc import OperationalError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_STORAGE_MESSAGE = "Storage operation unavailable."


class StorageUnavailableError(Exception):
    """A collector storage operation failed with a retryable database error."""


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
