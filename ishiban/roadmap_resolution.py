"""Decide which roadmap document serves a repository, through injected ports.

The policy prefers ``docs/roadmap.md`` at one resolved commit. It reuses a
stored export while that commit and the exporter binary are unchanged, and
never stores an export that a retry could improve. GitHub, SQLite and the
``mapsplice`` process stay in the adapters that supply the ports.
"""

import dataclasses as dc
import enum
import fnmatch
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

ROADMAP_PATHS = ("docs/roadmap.md", "roadmap.md")
DOCUMENT_EXCLUSIONS = ("contents.md", "roadmap.md", "*-roadmap.md")
_DOCUMENT_SUFFIXES = (".md", ".json", ".html")


class UnknownRevisionError(ValueError):
    """A revision outside ``RoadmapRevision``, for example ``"nightly"``."""


class RoadmapRevision(enum.StrEnum):
    """The closed set of revisions that a reader may ask for."""

    HEAD = "head"
    MAIN = "main"
    RELEASE = "release"

    @property
    def is_answered_by_commit(self) -> bool:
        """Whether a stored commit answers a read without asking GitHub.

        A branch keeps its name, so its stored commit describes it. A release
        does not: the page must name its tag, which only GitHub can confirm.
        """
        return self is not RoadmapRevision.RELEASE


def parse_revision(value: str) -> RoadmapRevision:
    """Name the requested revision, for example ``"release"``.

    Returns
    -------
    RoadmapRevision
        The matching member.

    Raises
    ------
    UnknownRevisionError
        For any other value, including a different case.
    """
    try:
        return RoadmapRevision(value)
    except ValueError as error:
        message = "Unknown roadmap revision."
        raise UnknownRevisionError(message) from error


def _eligible(name: str) -> bool:
    """Reject nested, ambiguous or multiline paths before prompt interpolation.

    Returns
    -------
    bool
        Whether a direct filename such as design.md can seed a project.
    """
    if not name.isprintable() or name.strip() != name:
        return False
    if any(char in name for char in "/\\`"):
        return False
    folded = name.casefold()
    return folded.endswith(_DOCUMENT_SUFFIXES) and not any(
        fnmatch.fnmatchcase(folded, pattern) for pattern in DOCUMENT_EXCLUSIONS
    )


def default_documents(names: tuple[str, ...]) -> list[str]:
    """Select stable direct references, for example docs/design.md.

    Returns
    -------
    list
        Distinct eligible paths in deterministic order, preserving case.
    """
    return sorted({f"docs/{name}" for name in names if _eligible(name)})


class RoadmapRef(typ.NamedTuple):
    """A revision resolved once, for example release ``v1.0`` at a commit."""

    name: str
    oid: str


class RoadmapKey(typ.NamedTuple):
    """Name one reusable export, for example ``("a/b", commit, digest)``.

    ``exporter_sha256`` is None when no usable exporter was found, so a later
    installation builds the structured export.
    """

    repository: str
    commit_oid: str
    exporter_sha256: str | None


@dc.dataclass(frozen=True, slots=True)
class RoadmapSource:
    """Roadmap text at a commit, for example docs/roadmap.md."""

    path: str
    blob_oid: str
    markdown: str
    export: dict[str, object] | None = None
    documents: tuple[str, ...] | None = None


@dc.dataclass(frozen=True, slots=True)
class CachedRoadmap:
    """A stored result; ``source`` is None when the commit has no roadmap."""

    source: RoadmapSource | None
    ref: RoadmapRef


class ExporterIdentity(typ.NamedTuple):
    """The binary that would run, for example ``(digest, "/usr/bin/mapsplice")``."""

    sha256: str
    path: str


class ExportOutcome(typ.NamedTuple):
    """One export attempt, for example ``ExportOutcome(None, is_final=False)``.

    ``is_final`` is false after a timeout, a signal or a spawn failure, which a
    later attempt with the same binary might not repeat.
    """

    export: dict[str, object] | None
    is_final: bool


class Resolution(typ.NamedTuple):
    """A source and how it was obtained, for example ``"revalidated"``.

    ``is_final`` is false when a later read must not reuse this result.
    """

    source: RoadmapSource | None
    freshness: typ.Literal["cached", "revalidated", "refreshed"]
    is_final: bool = True
    ref: RoadmapRef | None = None


class Publications(typ.Protocol):
    """Share one repository's result between the collector and the API.

    Writes carry the start time of their check. ``save`` and ``forget`` leave a
    row from a later check alone, so a slow check cannot undo a newer one.
    """

    async def recent(
        self, repository: str, exporter_sha256: str | None, age: int
    ) -> CachedRoadmap | None:
        """Return a result checked with this exporter within ``age`` seconds."""
        ...

    async def lookup(self, key: RoadmapKey) -> CachedRoadmap | None:
        """Return the result stored for exactly this commit and exporter."""
        ...

    async def save(self, key: RoadmapKey, source: RoadmapSource | None) -> bool:
        """Replace the repository's result, including a confirmed absence.

        Returns
        -------
        bool
            False, without a write, if access ended during the read or a
            later check has already stored its result.
        """
        ...

    async def forget(self, repository: str) -> None:
        """Drop a result, and refuse the results of checks that began earlier."""
        ...


@dc.dataclass(frozen=True, slots=True)
class ResolutionPorts:
    """Bind one read's revision, text, storage and exporter operations.

    For example, a test supplies in-memory functions and resolves ``"a/b"``
    without GitHub, SQLite or a child process.
    """

    ref: cabc.Callable[[str], cabc.Awaitable[RoadmapRef | None]]
    text: cabc.Callable[[RoadmapKey, str], cabc.Awaitable[RoadmapSource | None]]
    identify: cabc.Callable[[], cabc.Awaitable[ExporterIdentity | None]]
    render: cabc.Callable[[str, ExporterIdentity], cabc.Awaitable[ExportOutcome]]
    publications: Publications
    discover: (
        cabc.Callable[[RoadmapKey], cabc.Awaitable[tuple[str, ...] | None]] | None
    ) = None

    async def refresh(self, repository: str) -> Resolution:
        """Reuse the export for the resolved commit and binary, or replace it.

        This is a command: it reads GitHub and may run the exporter and save.

        Returns
        -------
        Resolution
            The roadmap and its commit, or None when there is no roadmap.
        """
        ref = await self.ref(repository)
        if ref is None:
            await self.publications.forget(repository)
            return Resolution(None, "refreshed")
        exporter = await self.identify()
        key = RoadmapKey(repository, ref.oid, exporter.sha256 if exporter else None)
        hit = await self.publications.lookup(key)
        if hit is None:
            # Retire the superseded row even if the new blob never arrives.
            await self.publications.forget(repository)
            key, result = await self._build(key)
        else:
            # Saving again restarts the period in which reads skip GitHub.
            result = Resolution(hit.source, "revalidated")
        source = await self._with_documents(key, result.source)
        result = result._replace(source=source, ref=ref)
        if result.is_final and not await self.publications.save(key, result.source):
            return result._replace(is_final=False)
        return result

    async def _with_documents(
        self, key: RoadmapKey, source: RoadmapSource | None
    ) -> RoadmapSource | None:
        """List the documents beside a roadmap that has no stored listing.

        Returns
        -------
        RoadmapSource or None
            The source, whose ``documents`` stay None until a listing succeeds.
        """
        if self.discover is None or source is None:
            return source
        if source.documents is not None:
            return source
        return dc.replace(source, documents=await self.discover(key))

    async def _build(self, key: RoadmapKey) -> tuple[RoadmapKey, Resolution]:
        """Fetch the text at the keyed commit and export it.

        Returns
        -------
        tuple
            The key naming the binary that actually ran, and the result.
        """
        source = await self._first_source(key)
        if source is None:
            return key, Resolution(None, "refreshed")
        # The download can outlast a mapsplice upgrade, so identify it again.
        exporter = await self.identify()
        if exporter is None:
            return key._replace(exporter_sha256=None), Resolution(source, "refreshed")
        outcome = await self.render(source.markdown, exporter)
        return key._replace(exporter_sha256=exporter.sha256), Resolution(
            dc.replace(source, export=outcome.export),
            "refreshed",
            is_final=outcome.is_final,
        )

    async def _first_source(self, key: RoadmapKey) -> RoadmapSource | None:
        """Prefer the documentation directory over the repository root.

        Returns
        -------
        RoadmapSource or None
            The first document that exists at the commit.
        """
        for path in ROADMAP_PATHS:
            source = await self.text(key, path)
            if source is not None:
                return source
        return None
