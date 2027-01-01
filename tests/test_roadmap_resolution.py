"""Check the roadmap reuse policy with in-memory ports and no adapters."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.roadmap_resolution import (
    ROADMAP_PATHS,
    CachedRoadmap,
    DocumentListing,
    ExporterIdentity,
    ExportOutcome,
    ListingState,
    ResolutionPorts,
    RoadmapKey,
    RoadmapRef,
    RoadmapSource,
)

_OLD = ExporterIdentity("a" * 64, "/usr/bin/mapsplice")
_NEW = ExporterIdentity("b" * 64, "/usr/bin/mapsplice")


class _World:
    """Hold one repository's remote text, binary and stored export."""

    def __init__(self) -> None:
        """Start with a documented repository and the old binary."""
        self.commit: str | None = "c1"
        self.files: dict[str, str] = {ROADMAP_PATHS[0]: "# Docs"}
        self.binaries: list[ExporterIdentity | None] = [_OLD]
        self.is_transient = False
        self.is_readable = True
        self.stored: tuple[RoadmapKey, RoadmapSource | None] | None = None
        self.exports = 0
        self.listing: DocumentListing = ListingState.FAILED
        self.listed: list[str] = []

    async def ref(self, repository: str) -> RoadmapRef | None:
        """Resolve the scripted branch to the current commit.

        Returns
        -------
        RoadmapRef or None
            None for an empty repository.
        """
        del repository
        return None if self.commit is None else RoadmapRef("main", self.commit)

    async def text(self, key: RoadmapKey, path: str) -> RoadmapSource | None:
        """Return one file at the current commit.

        Returns
        -------
        RoadmapSource or None
            None when the path is absent.
        """
        assert key.commit_oid == self.commit, "Read the commit that was checked."
        markdown = self.files.get(path)
        return None if markdown is None else RoadmapSource(path, "blob", markdown)

    async def discover(self, key: RoadmapKey) -> DocumentListing:
        """Record the listed commit and return the scripted outcome.

        Returns
        -------
        tuple or None
            FAILED for a failed listing.
        """
        self.listed.append(key.commit_oid)
        return self.listing

    async def identify(self) -> ExporterIdentity | None:
        """Return the installed binary, moving to a replacement if one waits.

        Returns
        -------
        ExporterIdentity or None
            None when no exporter is installed.
        """
        return self.binaries.pop(0) if len(self.binaries) > 1 else self.binaries[0]

    async def render(self, markdown: str, identity: ExporterIdentity) -> ExportOutcome:
        """Export text with the named binary.

        Returns
        -------
        ExportOutcome
            A document naming its binary, or a transient failure.
        """
        self.exports += 1
        if self.is_transient:
            return ExportOutcome(None, is_final=False)
        document: dict[str, object] = {"text": markdown, "by": identity.sha256}
        return ExportOutcome(document, is_final=True)

    async def lookup(self, key: RoadmapKey) -> CachedRoadmap | None:
        """Match the whole key.

        Returns
        -------
        CachedRoadmap or None
            The stored result for exactly this key.
        """
        if self.stored is None or self.stored[0] != key:
            return None
        return CachedRoadmap(self.stored[1], RoadmapRef("main", key.commit_oid))

    async def recent(
        self, repository: str, exporter_sha256: str | None, age: int
    ) -> CachedRoadmap | None:
        """Fail, because a resolution must always check the commit.

        Raises
        ------
        AssertionError
            Always.
        """
        message = f"Do not trust {repository}, {exporter_sha256} or {age}."
        raise AssertionError(message)

    async def save(self, key: RoadmapKey, source: RoadmapSource | None) -> bool:
        """Keep one result for the repository, unless access has ended.

        Returns
        -------
        bool
            Whether the repository is still readable.
        """
        if self.is_readable:
            self.stored = (key, source)
        return self.is_readable

    async def forget(self, repository: str) -> None:
        """Drop the repository's result."""
        del repository
        self.stored = None

    def ports(self) -> ResolutionPorts:
        """Bind the policy to this world.

        Returns
        -------
        ResolutionPorts
            Ports without an external effect.
        """
        return ResolutionPorts(
            self.ref, self.text, self.identify, self.render, self, self.discover
        )


@pytest.mark.asyncio
async def test_replaced_binary_is_recorded_under_its_own_digest() -> None:
    """A mapsplice upgrade during the download must not poison the old key."""
    world = _World()
    world.binaries = [_OLD, _NEW]
    result = await world.ports().refresh("a/b")
    assert world.stored is not None, "A final export must be stored."
    assert world.stored[0].exporter_sha256 == _NEW.sha256, (
        "Store the export under the binary that made it."
    )
    assert result.source is not None, "The document exists."
    assert result.source.export == {"text": "# Docs", "by": _NEW.sha256}, (
        "Serve the export from the same binary."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("binaries", [[None], [_OLD, None]])
async def test_missing_exporter_keeps_the_markdown(
    binaries: list[ExporterIdentity | None],
) -> None:
    """Without a usable binary the source survives, and an install rebuilds it."""
    world = _World()
    world.binaries = binaries
    result = await world.ports().refresh("a/b")
    assert result.source == RoadmapSource(
        ROADMAP_PATHS[0], "blob", "# Docs", documents=ListingState.FAILED
    ), "Serve Markdown without an export."
    assert world.stored is not None, "Markdown without an exporter is final."
    assert world.stored[0].exporter_sha256 is None, "Name no binary for this result."
    world.binaries = [_NEW]
    rebuilt = await world.ports().refresh("a/b")
    assert rebuilt.source is not None, "The document still exists."
    assert rebuilt.source.export is not None, "A new binary must build the export."


_STEPS = st.lists(
    st.tuples(
        st.sampled_from(["c1", "c2", None]),
        st.sampled_from([_OLD, _NEW, None]),
        st.sampled_from([(), ROADMAP_PATHS[:1], ROADMAP_PATHS[1:], ROADMAP_PATHS]),
        st.booleans(),
    ),
    min_size=1,
    max_size=8,
)


def _check_source(
    source: RoadmapSource | None, markdown: str, binary: ExporterIdentity | None
) -> None:
    """Require the preferred document and no export from another binary."""
    assert source is not None, "A present document must be served."
    assert source.markdown == markdown, "Prefer docs, and read only the checked commit."
    if source.export is not None:
        assert binary is not None, "Only an installed binary can export."
        assert source.export["by"] == binary.sha256, (
            "Never reuse another binary's export."
        )


@given(steps=_STEPS)
@pytest.mark.asyncio
async def test_every_read_matches_its_commit_and_binary(
    steps: list[tuple[str | None, ExporterIdentity | None, tuple[str, ...], bool]],
) -> None:
    """No sequence of pushes, upgrades and failures can serve a foreign export."""
    world = _World()
    layout: dict[str, tuple[str, ...]] = {}
    for commit, binary, paths, is_transient in steps:
        # A commit is immutable, so its first layout stays in force.
        paths = layout.setdefault(commit or "", paths)
        world.commit, world.binaries = commit, [binary]
        world.files = {path: f"{commit}:{path}" for path in paths}
        world.is_transient = is_transient
        result = await world.ports().refresh("a/b")
        assert result.ref == (commit and RoadmapRef("main", commit)), (
            "Every outcome must name the commit that was checked."
        )
        if commit is None or not paths:
            assert result.source is None, "An absent document has no source."
            continue
        _check_source(result.source, f"{commit}:{paths[0]}", binary)
        if not result.is_final:
            assert world.stored is None, "Neither store a failure nor keep old text."


_LISTINGS = st.lists(
    st.tuples(
        st.sampled_from(["c1", "c2"]),
        st.sampled_from([_OLD, _NEW]),
        st.sampled_from(["failed", "empty", "found"]),
    ),
    min_size=1,
    max_size=8,
)


@given(steps=_LISTINGS)
@pytest.mark.asyncio
async def test_a_listing_is_read_until_it_succeeds_and_then_kept(
    steps: list[tuple[str, ExporterIdentity, str]],
) -> None:
    """A gap is retried without an export, and a stored listing is reused."""
    world = _World()
    for commit, binary, outcome in steps:
        listings: dict[str, DocumentListing] = {
            "failed": ListingState.FAILED,
            "empty": (),
            "found": (f"{commit}.md",),
        }
        world.commit, world.binaries[:] = commit, [binary]
        world.listing, world.listed = listings[outcome], []
        hit = await world.lookup(RoadmapKey("a/b", commit, binary.sha256))
        kept = hit.source.documents if hit and hit.source else None
        exports = world.exports
        result = await world.ports().refresh("a/b")
        assert result.source is not None, "A failed listing must not hide the roadmap."
        assert world.listed == ([commit] if not isinstance(kept, tuple) else []), (
            "List the checked commit until one listing succeeds."
        )
        expected = world.listing if not isinstance(kept, tuple) else kept
        assert result.source.documents == expected, "Keep the commit's own listing."
        assert world.exports == exports + (hit is None), (
            "A listing must never cause another export."
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("is_transient", "expected"),
    [(False, ("revalidated", 1)), (True, ("refreshed", 2))],
)
async def test_only_final_exports_are_reused(
    *, is_transient: bool, expected: tuple[str, int]
) -> None:
    """An unchanged key skips the exporter only after a final result."""
    world = _World()
    world.is_transient = is_transient
    await world.ports().refresh("a/b")
    again = await world.ports().refresh("a/b")
    assert (again.freshness, world.exports) == expected, (
        "Reuse a final export and retry a transient one."
    )


@pytest.mark.asyncio
async def test_refused_save_is_not_final() -> None:
    """Text read while access ended must not be reused by a later read."""
    world = _World()
    world.is_readable = False
    result = await world.ports().refresh("a/b")
    assert not result.is_final, "Keep no worker-local copy of refused text."
    assert world.stored is None, "Store nothing for a refused repository."
