"""Roadmap exports reused by commit and ``mapsplice`` binary digest.

Each repository keeps one row. A read returns it only when both the default
branch commit and the exporter digest still match, so a new commit or a
replaced binary always yields a fresh export.
"""

import dataclasses as dc
import typing as typ

import msgspec
import sqlalchemy as sa

from ishiban.roadmap_resolution import CachedRoadmap, RoadmapSource
from ishiban.storage.remote_cache import DEFAULT_GITHUB_HOST

if typ.TYPE_CHECKING:
    from ishiban.roadmap_resolution import RoadmapKey
    from ishiban.storage.remote_cache import RemoteCacheStore


# Stored in place of a digest when no exporter could run.
_NO_EXPORTER = "unavailable"

_UPSERT = sa.text(
    "INSERT INTO roadmap_exports (github_host, repository, commit_oid, "
    "exporter_sha256, file_path, blob_oid, raw_markdown, export_json, cached_at) "
    "VALUES (:host, :repo, :commit, :exporter, :path, :blob, :markdown, "
    ":export, :now) ON CONFLICT(github_host, repository) DO UPDATE SET "
    "commit_oid = excluded.commit_oid, exporter_sha256 = excluded.exporter_sha256, "
    "file_path = excluded.file_path, blob_oid = excluded.blob_oid, "
    "raw_markdown = excluded.raw_markdown, export_json = excluded.export_json, "
    "cached_at = excluded.cached_at"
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

    async def save(self, key: RoadmapKey, source: RoadmapSource | None) -> None:
        """Replace the repository's row with one export or a recorded absence."""
        export = None
        if source is not None and source.export is not None:
            export = msgspec.json.encode(source.export).decode()
        async with self.store.engine.begin() as conn:
            await conn.execute(
                _UPSERT,
                {
                    **_key_parameters(key),
                    "path": None if source is None else source.path,
                    "blob": None if source is None else source.blob_oid,
                    "markdown": None if source is None else source.markdown,
                    "export": export,
                    "now": self.store.clock.now_iso(),
                },
            )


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
