"""Remove repository text when the GitHub App loses its proof of access.

Every remote-cache table that holds text from a repository must appear in both
tuples below. The App-change and revocation paths run them inside their own
transactions, so access and text always change together.
"""

import dataclasses as dc
import typing as typ
import weakref

import sqlalchemy as sa

if typ.TYPE_CHECKING:
    import contextlib

    from sqlalchemy.ext.asyncio import AsyncConnection

_PURGE_ALL = (
    sa.text("DELETE FROM github_issues"),
    sa.text("DELETE FROM roadmap_exports"),
)
# ``remote_cache_roadmaps`` stores ``a/b@main`` beside ``a/b``. The roadmap
# statement strips that suffix, so losing access removes every revision.
_PURGE_REPOSITORY = (
    sa.text(
        "DELETE FROM github_issues WHERE github_host = :host AND repository = :repo"
    ),
    sa.text(
        "DELETE FROM roadmap_exports WHERE github_host = :host "
        "AND substr(repository, 1, instr(repository || '@', '@') - 1) = :repo"
    ),
)


async def purge_all_text(conn: AsyncConnection) -> int:
    """Delete all repository text, for example after an App or host change.

    Another host can hold a different repository under the same name, so public
    text goes too.

    Returns
    -------
    int
        Number of rows deleted across every table that holds text.
    """
    purged = 0
    for statement in _PURGE_ALL:
        deleted = await conn.execute(statement)
        purged += int(deleted.rowcount or 0)
    return purged


async def purge_repository_text(
    conn: AsyncConnection, host: str, repository: str
) -> int:
    """Delete one repository's text, for example after its App is removed.

    Returns
    -------
    int
        Number of rows deleted across every table that holds text.
    """
    purged = 0
    for statement in _PURGE_REPOSITORY:
        deleted = await conn.execute(statement, {"host": host, "repo": repository})
        purged += int(deleted.rowcount or 0)
    return purged


@dc.dataclass(eq=False, slots=True, weakref_slot=True)
class RoadmapCopy:
    """Track one pending or cached document for the lifetime of its access."""

    repository: str
    is_revoked: bool = False
    expires_at: float = 0
    payload: dict[str, object] | None = None


class RoadmapAccess:
    """Retire this worker's copies whenever their SQLite rows are purged."""

    def __init__(self) -> None:
        """Let the reader own the bounded cache and the lifetime of each read."""
        self._copies: weakref.WeakSet[RoadmapCopy] = weakref.WeakSet()
        self._purging: set[str | None] = set()
        self._is_resetting = False

    def begin_reset(self) -> None:
        """Stop admission before any reset await, including sync cancellation."""
        self._is_resetting = True
        self.retire()

    def finish_reset(self) -> None:
        """Allow fresh registrations only after the replacement schema is ready."""
        self._is_resetting = False

    def begin_roadmap_read(self, repository: str) -> RoadmapCopy:
        """Register a read before waiting for a slot, for example for a/b.

        Returns
        -------
        RoadmapCopy
            A pending copy whose access can end during any await.
        """
        blocked = (
            self._is_resetting or None in self._purging or repository in self._purging
        )
        copy = RoadmapCopy(repository, is_revoked=blocked)
        self._copies.add(copy)
        return copy

    def retire(self, repository: str | None = None) -> None:
        """Discard one repository's text, or all text on a change of App."""
        for copy in self._copies:
            if repository is None or copy.repository == repository:
                copy.is_revoked = True
                copy.payload = None

    def purging(
        self, stack: contextlib.AsyncExitStack, repository: str | None = None
    ) -> None:
        """Refuse reads until the exclusive writer exits, even on rollback.

        A second reader can see the old SQLite snapshot until commit. For
        example, its lookup can finish after the row is deleted.
        """
        self.retire(repository)
        self._purging.add(repository)
        stack.callback(self._purging.discard, repository)
