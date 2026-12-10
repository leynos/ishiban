"""Failing shared default-branch stores for bounded diagnostic tests."""

import sqlite3

from sqlalchemy.exc import OperationalError


class FailingReadStore:
    """Fail shared-default reads like an unavailable SQLite store."""

    workspace_id = "workspace"

    @staticmethod
    async def repository_defaults() -> dict[str, tuple[str, float, float]]:
        """Raise the storage error the caller must report.

        Raises
        ------
        OperationalError
            Always, to exercise the bounded diagnostic.
        """
        message = "read"
        raise OperationalError(message, {}, sqlite3.OperationalError())


class FailingWriteStore:
    """Fail shared-default writes like an unavailable SQLite store."""

    @staticmethod
    async def remember_repository_defaults(
        _values: dict[str, tuple[str, float, float]],
    ) -> None:
        """Raise the storage error the caller must report.

        Raises
        ------
        OperationalError
            Always, to exercise the bounded diagnostic.
        """
        message = "write"
        raise OperationalError(message, {}, sqlite3.OperationalError())
