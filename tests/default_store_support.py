"""Failing shared default-branch stores for bounded diagnostic tests."""

import sqlite3
import typing as typ

from sqlalchemy.exc import OperationalError

if typ.TYPE_CHECKING:
    from ishiban.default_branch_cache import SharedDefaultBranchFact


class FailingReadStore:
    """Fail shared-default reads like an unavailable SQLite store."""

    workspace_id = "workspace"

    @staticmethod
    async def repository_defaults() -> dict[str, SharedDefaultBranchFact]:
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
        _values: dict[str, SharedDefaultBranchFact],
    ) -> None:
        """Raise the storage error the caller must report.

        Raises
        ------
        OperationalError
            Always, to exercise the bounded diagnostic.
        """
        message = "write"
        raise OperationalError(message, {}, sqlite3.OperationalError())
