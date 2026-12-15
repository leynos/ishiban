"""Roadmap exports reused by commit and ``mapsplice`` binary digest.

Each repository keeps one row per selector. A read requires that both the
resolved commit and the exporter digest still match, so a new commit or a
replaced binary always yields a fresh export.
"""

import dataclasses as dc
import typing as typ

import msgspec
import sqlalchemy as sa

from ishiban.roadmap_resolution import (
    CachedRoadmap,
    RoadmapKey,
    RoadmapRef,
    RoadmapSource,
)
from ishiban.storage.remote_cache import DEFAULT_GITHUB_HOST

if typ.TYPE_CHECKING:
    from ishiban.storage.remote_cache import RemoteCacheStore

_UPSERT = sa.text(
    "INSERT INTO roadmap_exports (github_host, repository, commit_oid, "
    "exporter_sha256, file_path, blob_oid, raw_markdown, export_json, cached_at) "
    "VALUES (:host, :repository, :commit_oid, :exporter_sha256, :path, :blob, "
    ":markdown, "
    ":export, :now) ON CONFLICT(github_host, repository) DO UPDATE SET "
    "commit_oid = excluded.commit_oid, exporter_sha256 = excluded.exporter_sha256, "
    "file_path = excluded.file_path, blob_oid = excluded.blob_oid, "
    "raw_markdown = excluded.raw_markdown, export_json = excluded.export_json, "
    "cached_at = excluded.cached_at "
    "WHERE roadmap_exports.cached_at <= excluded.cached_at"
)


@dc.dataclass(frozen=True, slots=True)
class SharedPublications:
    """Bind writes to the start of a check so slower checks cannot regress a row."""

    store: RemoteCacheStore
    checked_at: str
    revision: str = "head"

    def _scope(self, repository: str) -> str:
        """Keep existing head keys and isolate selectors such as a/b@main.

        Returns
        -------
        str
            A storage key using a separator forbidden in GitHub names.
        """
        return (
            repository if self.revision == "head" else f"{repository}@{self.revision}"
        )

    async def lookup(self, key: RoadmapKey) -> CachedRoadmap | None:
        """Return the export made for this commit and binary, if one is stored.

        Returns
        -------
        CachedRoadmap or None
            A hit, or None when either part of the key has changed.
        """
        async with self.store.engine.connect() as conn:
            row = (
                await conn.execute(
                    sa.text(
                        "SELECT file_path, blob_oid, raw_markdown, export_json "
                        "FROM roadmap_exports WHERE github_host = :host "
                        "AND repository = :repository AND commit_oid = :commit_oid "
                        "AND exporter_sha256 = :exporter_sha256"
                    ),
                    {
                        "host": DEFAULT_GITHUB_HOST,
                        **key._asdict(),
                        "repository": self._scope(key.repository),
                    },
                )
            ).one_or_none()
        if row is None:
            return None
        path, blob_oid, markdown, export = row
        ref = RoadmapRef(self.revision, key.commit_oid)
        if path is None:
            return CachedRoadmap(None, ref)
        decoded = None if export is None else msgspec.json.decode(export, type=dict)
        return CachedRoadmap(RoadmapSource(path, blob_oid, markdown, decoded), ref)

    async def save(
        self,
        key: RoadmapKey,
        source: RoadmapSource | None,
    ) -> None:
        """Replace the repository's row with one export or a recorded absence."""
        export = None
        if source is not None and source.export is not None:
            export = msgspec.json.encode(source.export).decode()
        async with self.store.engine.begin() as conn:
            await conn.execute(
                _UPSERT,
                {
                    "host": DEFAULT_GITHUB_HOST,
                    **key._asdict(),
                    "repository": self._scope(key.repository),
                    "path": None if source is None else source.path,
                    "blob": None if source is None else source.blob_oid,
                    "markdown": None if source is None else source.markdown,
                    "export": export,
                    "now": self.checked_at,
                },
            )

    async def recent(
        self, repository: str, digest: str, age: int
    ) -> CachedRoadmap | None:
        """Find a recent publication without trusting a worker-local document.

        Returns
        -------
        CachedRoadmap or None
            The same binary's publication, including confirmed absence. A concurrent
            replacement between reads becomes a miss through the exact key check.
        """
        # The row stores a commit, not the mutable latest release's tag name.
        if self.revision == "release":
            return None
        async with self.store.engine.connect() as conn:
            commit = await conn.scalar(
                sa.text(
                    "SELECT commit_oid FROM roadmap_exports WHERE github_host=:host "
                    "AND repository=:repo AND exporter_sha256=:digest "
                    "AND unixepoch('now') - unixepoch(cached_at) BETWEEN 0 AND :age"
                ),
                {
                    "host": DEFAULT_GITHUB_HOST,
                    "repo": self._scope(repository),
                    "digest": digest,
                    "age": age,
                },
            )
        if commit is None:
            return None
        return await self.lookup(RoadmapKey(repository, str(commit), digest))

    async def forget(self, repository: str) -> None:
        """Remove an earlier publication when a repository loses its last branch."""
        async with self.store.engine.begin() as conn:
            await conn.execute(
                sa.text(
                    "DELETE FROM roadmap_exports WHERE github_host=:host "
                    "AND repository=:repo AND cached_at<=:checked"
                ),
                {
                    "host": DEFAULT_GITHUB_HOST,
                    "repo": self._scope(repository),
                    "checked": self.checked_at,
                },
            )
