"""Resolve a revision-specific document through application-owned ports.

For example, an unchanged commit and exporter reuse the stored result even
when the client requests revalidation. Only final exports are reusable.
"""

import dataclasses as dc
import typing as typ

from ishiban.roadmap_collection import RECHECK_SECONDS

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class RoadmapRef(typ.NamedTuple):
    """Identify a resolved branch or release, for example v1 at its commit."""

    name: str
    oid: str


class RoadmapKey(typ.NamedTuple):
    """Identify an export by repository, immutable revision and exporter."""

    repository: str
    commit_oid: str
    exporter_sha256: str


@dc.dataclass(frozen=True, slots=True)
class RoadmapSource:
    """The original Markdown and its optional structured representation."""

    path: str
    blob_oid: str
    markdown: str
    export: dict[str, object] | None = None


@dc.dataclass(frozen=True, slots=True)
class CachedRoadmap:
    """Distinguish a known absence from a cache miss."""

    source: RoadmapSource | None
    ref: RoadmapRef


class ExportOutcome(typ.NamedTuple):
    """An export is final unless repeating the attempt could recover it."""

    export: dict[str, object] | None
    is_final: bool


class Resolution(typ.NamedTuple):
    """A document or confirmed absence, with its verification status."""

    source: RoadmapSource | None
    freshness: str
    is_final: bool = True
    ref: RoadmapRef | None = None


class Publications(typ.Protocol):
    """Access the shared publication for a repository and binary."""

    async def recent(
        self, repository: str, digest: str, age: int
    ) -> CachedRoadmap | None:
        """Look up a recent document, e.g. before a page read."""
        ...

    async def lookup(self, key: RoadmapKey) -> CachedRoadmap | None:
        """Reuse only a matching revision and exporter."""
        ...

    async def save(self, key: RoadmapKey, source: RoadmapSource | None) -> None:
        """Publish a verified result, including confirmed absence."""
        ...

    async def forget(self, repository: str) -> None:
        """Retire the document when no head exists."""
        ...


@dc.dataclass(frozen=True, slots=True)
class ResolutionPorts:
    """Bind revision, text, publication and optional rendering operations."""

    head: cabc.Callable[[str], cabc.Awaitable[RoadmapRef | None]]
    text: cabc.Callable[[RoadmapKey, str], cabc.Awaitable[RoadmapSource | None]]
    publications: Publications
    render: cabc.Callable[[str], cabc.Awaitable[ExportOutcome]] | None

    async def resolve(
        self, repository: str, digest: str, *, refresh: bool
    ) -> Resolution:
        """Resolve a page read or a collector revalidation.

        Returns
        -------
        Resolution
            A recent copy, a verified key hit, or a newly built document.
        """
        if not refresh:
            recent = await self.publications.recent(repository, digest, RECHECK_SECONDS)
            if recent is not None:
                return Resolution(recent.source, "cached", ref=recent.ref)
        ref = await self.head(repository)
        if ref is None:
            await self.publications.forget(repository)
            return Resolution(None, "refreshed")
        key = RoadmapKey(repository, ref.oid, digest)
        cached = await self.publications.lookup(key)
        if cached is not None:
            await self.publications.save(key, cached.source)
            return Resolution(cached.source, "revalidated", ref=ref)
        result = await self._build(key)
        if result.is_final:
            await self.publications.save(key, result.source)
        return result._replace(ref=ref)

    async def _build(self, key: RoadmapKey) -> Resolution:
        """Prefer the documentation directory at the exact verified revision.

        Returns
        -------
        Resolution
            A Markdown fallback survives a failed rendering attempt.
        """
        for path in ("docs/roadmap.md", "roadmap.md"):
            source = await self.text(key, path)
            if source is None:
                continue
            if self.render is None:
                return Resolution(source, "refreshed")
            outcome = await self.render(source.markdown)
            return Resolution(
                dc.replace(source, export=outcome.export), "refreshed", outcome.is_final
            )
        return Resolution(None, "refreshed")
