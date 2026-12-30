"""Roadmap exports reused by commit and ``mapsplice`` binary digest.

Each repository keeps one row. A read returns it only when both the default
branch commit and the exporter digest still match, so a new commit or a
replaced binary always yields a fresh export.
"""

import dataclasses as dc
import logging
import typing as typ

import msgspec
import sqlalchemy as sa

from ishiban.roadmap_resolution import CachedRoadmap, RoadmapSource
from ishiban.storage.remote_cache import DEFAULT_GITHUB_HOST

if typ.TYPE_CHECKING:
    from ishiban.roadmap_resolution import RoadmapKey
    from ishiban.storage.remote_cache import RemoteCacheStore
    from ishiban.storage.remote_cache_privacy import RoadmapCopy

LOGGER = logging.getLogger(__name__)

# Stored in place of a digest when no exporter could run.
_NO_EXPORTER = "unavailable"

# The access check shares the statement, so a revocation cannot fall between them.
_SAVE_IF_READABLE = sa.text(
    "INSERT INTO roadmap_exports (github_host, repository, commit_oid, "
    "exporter_sha256, file_path, blob_oid, raw_markdown, export_json, cached_at) "
    "SELECT :host, :repo, :commit, :exporter, :path, :blob, :markdown, "
    ":export, :now FROM github_repositories WHERE github_host = :host "
    "AND repository = :repo AND access_status IN ('accessible', 'unknown') "
    "ON CONFLICT(github_host, repository) DO UPDATE SET "
    "commit_oid = excluded.commit_oid, exporter_sha256 = excluded.exporter_sha256, "
    "file_path = excluded.file_path, blob_oid = excluded.blob_oid, "
    "raw_markdown = excluded.raw_markdown, export_json = excluded.export_json, "
    "cached_at = excluded.cached_at"
)
# Keep the current write even if the clock repeats or moves backwards.
_TRIM = sa.text(
    "DELETE FROM roadmap_exports WHERE rowid IN ("
    "SELECT rowid FROM roadmap_exports "
    "WHERE NOT (github_host = :host AND repository = :repo) "
    "ORDER BY cached_at DESC, rowid DESC LIMIT -1 OFFSET 63)"
)
_SELECT = sa.text(
    "SELECT file_path, blob_oid, raw_markdown, export_json FROM roadmap_exports "
    "WHERE github_host = :host AND repository = :repo AND commit_oid = :commit "
    "AND exporter_sha256 = :exporter"
)


@dc.dataclass(frozen=True, slots=True)
class SharedPublications:
    """Store the exports that every read in this cache directory can reuse."""

    store: RemoteCacheStore
    pending: RoadmapCopy | None = None

    async def lookup(self, key: RoadmapKey) -> CachedRoadmap | None:
        """Return the export made for this commit and binary, if one is stored.

        Returns
        -------
        CachedRoadmap or None
            A hit, or None when either part of the key has changed.
        """
        async with self.store.engine.connect() as conn:
            row = (await conn.execute(_SELECT, _key_parameters(key))).one_or_none()
        if row is None:
            return None
        path, blob_oid, markdown, export = row
        if path is None:
            return CachedRoadmap(None)
        decoded = None if export is None else msgspec.json.decode(export, type=dict)
        return CachedRoadmap(RoadmapSource(path, blob_oid, markdown, decoded))

    async def save(self, key: RoadmapKey, source: RoadmapSource | None) -> bool:
        """Replace the repository's row with one export or a recorded absence.

        A read can outlast the App's access. Its text must not return after the
        purge in ``remote_cache_privacy``, so a refused repository gets no row.

        Returns
        -------
        bool
            Whether the repository was still readable and the row was written.
        """
        export = None
        if source is not None and source.export is not None:
            export = msgspec.json.encode(source.export).decode()
        async with self.store.write() as conn:
            # Check after reserving the SQLite writer. Access can be revoked
            # and restored while the download is in flight.
            if self.pending is not None and self.pending.is_revoked:
                return False
            saved = await conn.execute(
                _SAVE_IF_READABLE,
                {
                    **_key_parameters(key),
                    "path": None if source is None else source.path,
                    "blob": None if source is None else source.blob_oid,
                    "markdown": None if source is None else source.markdown,
                    "export": export,
                    "now": self.store.clock.now_iso(),
                },
            )
            is_saved = saved.rowcount > 0
            if is_saved:
                await conn.execute(_TRIM, _key_parameters(key))
        if not is_saved:
            LOGGER.warning("Roadmap export not saved reason=access")
        return is_saved


def _key_parameters(key: RoadmapKey) -> dict[str, str]:
    """Return SQL parameters for one cache key.

    Returns
    -------
    dict
        Bound values for host, repository, commit and exporter.
    """
    return {
        "host": DEFAULT_GITHUB_HOST,
        "repo": key.repository,
        "commit": key.commit_oid,
        "exporter": key.exporter_sha256 or _NO_EXPORTER,
    }
