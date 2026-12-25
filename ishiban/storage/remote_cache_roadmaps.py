"""Roadmap exports reused by commit and ``mapsplice`` binary digest.

Each repository keeps one row per revision. ``lookup`` returns it only
when both the resolved commit and the exporter digest still match, so a new
commit or a replaced binary always yields a fresh export. ``recent`` trusts a
row that was checked within a given age, which spares a GitHub request.

``forget`` leaves an empty row with the time of its check. No key matches that
row, but it still refuses an older check that finishes later.
"""

import contextlib
import dataclasses as dc
import typing as typ

import msgspec
import sqlalchemy as sa

from ishiban import diagnostics
from ishiban.roadmap_resolution import (
    CachedRoadmap,
    DocumentListing,
    ListingState,
    RoadmapKey,
    RoadmapRef,
    RoadmapRevision,
    RoadmapSource,
)
from ishiban.storage.remote_cache import DEFAULT_GITHUB_HOST

if typ.TYPE_CHECKING:
    from ishiban.storage.remote_cache import RemoteCacheStore
    from ishiban.storage.remote_cache_privacy import RoadmapCopy

LOGGER = diagnostics.get_logger(__name__)

# Stored in place of a digest when no exporter could run.
_NO_EXPORTER = "unavailable"
# Stored in place of a commit and a digest when a check retires the document.
_RETIRED = ""

# The access check shares the statement, so a revocation cannot fall between them.
_SAVE_IF_READABLE = sa.text(
    "INSERT INTO roadmap_exports (github_host, repository, commit_oid, "
    "exporter_sha256, file_path, blob_oid, raw_markdown, export_json, "
    "documents_json, cached_at) "
    "SELECT :host, :repo, :commit, :exporter, :path, :blob, :markdown, "
    ":export, :documents, :now FROM github_repositories WHERE github_host = :host "
    "AND repository = :name AND access_status IN ('accessible', 'unknown') "
    "ON CONFLICT(github_host, repository) DO UPDATE SET "
    "commit_oid = excluded.commit_oid, exporter_sha256 = excluded.exporter_sha256, "
    "file_path = excluded.file_path, blob_oid = excluded.blob_oid, "
    "raw_markdown = excluded.raw_markdown, export_json = excluded.export_json, "
    "documents_json = excluded.documents_json, cached_at = excluded.cached_at "
    "WHERE roadmap_exports.cached_at <= excluded.cached_at"
)
_IS_READABLE = sa.text(
    "SELECT 1 FROM github_repositories WHERE github_host = :host "
    "AND repository = :name AND access_status IN ('accessible', 'unknown')"
)
# Keep the current write even if the clock repeats or moves backwards.
_TRIM = sa.text(
    "DELETE FROM roadmap_exports WHERE rowid IN ("
    "SELECT rowid FROM roadmap_exports "
    "WHERE NOT (github_host = :host AND repository = :repo) "
    "ORDER BY cached_at DESC, rowid DESC LIMIT -1 OFFSET 63)"
)
_SELECT = sa.text(
    "SELECT file_path, blob_oid, raw_markdown, export_json, documents_json "
    "FROM roadmap_exports WHERE github_host = :host AND repository = :repo "
    "AND commit_oid = :commit AND exporter_sha256 = :exporter"
)
_SELECT_RECENT = sa.text(
    "SELECT commit_oid FROM roadmap_exports WHERE github_host = :host "
    "AND repository = :repo AND exporter_sha256 = :exporter "
    "AND unixepoch(:now) >= unixepoch(cached_at) "
    "AND unixepoch(:now) - unixepoch(cached_at) < :age"
)
_FORGET = sa.text(
    "DELETE FROM roadmap_exports WHERE github_host = :host "
    "AND repository = :repo AND cached_at <= :now"
)


@dc.dataclass(frozen=True, slots=True)
class SharedPublications:
    """Store the exports that every read in this cache directory can reuse.

    ``checked_at`` is the start of the current check. For example, a check that
    began at 10:00 cannot replace a row from a check that began at 10:01.
    """

    store: RemoteCacheStore
    checked_at: str
    revision: RoadmapRevision = RoadmapRevision.HEAD
    pending: RoadmapCopy | None = None

    async def recent(
        self, repository: str, exporter_sha256: str | None, age: int
    ) -> CachedRoadmap | None:
        """Return a result checked within ``age`` seconds with this exporter.

        Returns
        -------
        CachedRoadmap or None
            The document or a confirmed absence, or None when a check is due.
        """
        parameters = {
            "host": DEFAULT_GITHUB_HOST,
            "repo": self._scope(repository),
            "exporter": exporter_sha256 or _NO_EXPORTER,
            "now": self.checked_at,
            "age": age,
        }
        async with self.store.engine.connect() as conn:
            commit = await conn.scalar(_SELECT_RECENT, parameters)
        if commit is None:
            return None
        return await self.lookup(RoadmapKey(repository, str(commit), exporter_sha256))

    async def lookup(self, key: RoadmapKey) -> CachedRoadmap | None:
        """Return the export made for this commit and binary, if one is stored.

        Returns
        -------
        CachedRoadmap or None
            A hit, or None when either part of the key has changed.
        """
        async with self.store.engine.connect() as conn:
            row = (await conn.execute(_SELECT, self._key(key))).one_or_none()
        if row is None:
            return None
        path, blob_oid, markdown, export, names = row
        ref = RoadmapRef(self.revision.value, key.commit_oid)
        if path is None:
            return CachedRoadmap(None, ref)
        decoded = None if export is None else msgspec.json.decode(export, type=dict)
        documents: DocumentListing = ListingState.NOT_LISTED
        if names is not None:
            with contextlib.suppress(msgspec.DecodeError):
                documents = msgspec.json.decode(names, type=tuple[str, ...])
        return CachedRoadmap(
            RoadmapSource(path, blob_oid, markdown, decoded, documents), ref
        )

    async def save(self, key: RoadmapKey, source: RoadmapSource | None) -> bool:
        """Replace the repository's row with one export or a recorded absence.

        A read can outlast the App's access. Its text must not return after the
        purge in ``remote_cache_privacy``, so a refused repository gets no row.
        A row from a later check also stays. Only the refusal is a warning,
        because the collector and the API may check one repository together.

        Returns
        -------
        bool
            Whether the row was written.
        """
        async with self.store.write() as conn:
            if self.pending is not None and self.pending.is_revoked:
                return False
            saved = await conn.execute(_SAVE_IF_READABLE, self._row(key, source))
            is_saved = saved.rowcount > 0
            if is_saved:
                await conn.execute(_TRIM, self._key(key))
            is_refused = not is_saved and not await conn.scalar(
                _IS_READABLE, {"host": DEFAULT_GITHUB_HOST, "name": key.repository}
            )
        if is_refused:
            LOGGER.warning("Roadmap export not saved reason=access")
        return is_saved

    async def forget(self, repository: str) -> None:
        """Retire the document unless a later check has already replaced it.

        For example, a check from 10:01 retires the row, and a check from 10:00
        that finishes afterwards cannot store its older document.
        """
        parameters = {
            **self._row(RoadmapKey(repository, _RETIRED, None), None),
            "exporter": _RETIRED,
        }
        async with self.store.write() as conn:
            if self.pending is not None and self.pending.is_revoked:
                return
            # The save skips a refused repository, whose text must still go.
            await conn.execute(_FORGET, parameters)
            await conn.execute(_SAVE_IF_READABLE, parameters)

    def _row(self, key: RoadmapKey, source: RoadmapSource | None) -> dict[str, object]:
        """Return SQL parameters for a complete row.

        Returns
        -------
        dict
            Bound values, with no text when ``source`` is None.
        """
        export = None
        if source is not None and source.export is not None:
            export = msgspec.json.encode(source.export).decode()
        return {
            **self._key(key),
            "name": key.repository,
            "path": None if source is None else source.path,
            "blob": None if source is None else source.blob_oid,
            "markdown": None if source is None else source.markdown,
            "export": export,
            "documents": (
                None
                if source is None or isinstance(source.documents, ListingState)
                else msgspec.json.encode(source.documents).decode()
            ),
            "now": self.checked_at,
        }

    def _scope(self, repository: str) -> str:
        """Name the row for this revision, for example ``a/b@main``.

        ``@`` cannot occur in a GitHub repository name. ``remote_cache_privacy``
        relies on it to find every row of one repository.

        Returns
        -------
        str
            The plain repository name for the default branch.
        """
        if self.revision is RoadmapRevision.HEAD:
            return repository
        return f"{repository}@{self.revision.value}"

    def _key(self, key: RoadmapKey) -> dict[str, str]:
        """Return SQL parameters for one cache key.

        Returns
        -------
        dict
            Bound values for host, repository, commit and exporter.
        """
        return {
            "host": DEFAULT_GITHUB_HOST,
            "repo": self._scope(key.repository),
            "commit": key.commit_oid,
            "exporter": key.exporter_sha256 or _NO_EXPORTER,
        }
