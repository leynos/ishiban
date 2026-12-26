"""Remove repository text when the GitHub App loses its proof of access.

Every remote-cache table that holds text from a repository must appear in both
tuples below. The App-change and revocation paths run them inside their own
transactions, so access and text always change together.
"""

import typing as typ

import sqlalchemy as sa

if typ.TYPE_CHECKING:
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
