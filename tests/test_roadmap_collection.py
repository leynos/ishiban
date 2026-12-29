"""Check event acknowledgement and the policy modules' imports."""

import ast
import asyncio
import dataclasses as dc
import fnmatch
import pathlib
import typing as typ
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.roadmap_collection import RECHECK_SECONDS, Changes, RoadmapCollection
from ishiban.roadmap_document_policy import DOCUMENT_EXCLUSIONS, default_documents


@pytest.mark.parametrize(
    "module", ["roadmap_collection", "roadmap_resolution", "roadmap_document_policy"]
)
def test_roadmap_domain_dependencies_point_inwards(module: str) -> None:
    """Reject direct framework, storage, transport, process and clock dependencies."""
    source = pathlib.Path(__file__).parents[1] / "ishiban" / f"{module}.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    imports = {
        name.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for name in node.names
    }
    imports.update(
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    )
    if module == "roadmap_document_policy":
        assert imports <= {"fnmatch"}, "Keep filename matching pure."
        return
    assert imports <= {
        "typing",
        "dataclasses",
        "enum",
        "collections.abc",
        "ishiban.roadmap_collection",
    }, "Infrastructure belongs outside roadmap policy."


@pytest.mark.asyncio
async def test_failed_publication_preserves_the_previous_validator() -> None:
    """Retry a failed change, deduplicate redelivery and cover missed events."""
    push = Changes("two", ("123",))
    feed = mock.AsyncMock()
    feed.changes = mock.AsyncMock(
        side_effect=[Changes("one", ()), push, push, push, None]
    )
    publisher = mock.AsyncMock(side_effect=[True, False, True, True, True])
    collection = RoadmapCollection(feed, publisher)
    repo = "a/b"
    results = [await collection.check(repo, now) for now in range(6)]
    assert results == [True, True, False, True, True, True], "Retry only failed work."
    assert feed.changes.await_args_list == [
        mock.call(repo, tag) for tag in (None, "one", "one", "two", "two")
    ], "Only confirmed changes may advance the validator."
    assert publisher.await_count == 3, "Redelivery must not rebuild."
    await collection.check(repo, 3 + RECHECK_SECONDS)
    collection.retire(lambda name: name == repo)
    await collection.check(repo, 4 + RECHECK_SECONDS)
    assert publisher.await_count == 5, "Recheck after expiry and relinking."


_REPOS = ("a/b", "a/c")


@dc.dataclass(slots=True)
class _World:
    """Script the feed and the publisher, and record how each was used."""

    page: Changes | None = None
    is_published: bool = True
    validators: list[str | None] = dc.field(default_factory=list)
    published: int = 0

    async def changes(self, repository: str, validator: str | None) -> Changes | None:
        """Return the scripted page after recording the validator.

        Returns
        -------
        Changes or None
            The page of the current step.
        """
        assert repository in _REPOS, "Read only the requested repository."
        self.validators.append(validator)
        return self.page

    async def publish(self, repository: str) -> bool:
        """Count one attempt and return its scripted outcome.

        Returns
        -------
        bool
            Whether this step's publication succeeds.
        """
        assert repository in _REPOS, "Publish only the requested repository."
        self.published += 1
        return self.is_published


class _Known(typ.NamedTuple):
    """What the collector may rely on after its last successful step."""

    deadline: float
    validator: str | None = None
    push: str | None = None


_PAGES = st.none() | st.builds(
    Changes,
    st.none() | st.sampled_from(["one", "two"]),
    st.lists(st.sampled_from(["1", "2", "3"]), max_size=2).map(tuple),
)
_CHECKS = st.tuples(
    st.sampled_from(_REPOS),
    st.integers(0, RECHECK_SECONDS),
    _PAGES,
    st.booleans(),
)
_STEPS = st.lists(_CHECKS | st.sets(st.sampled_from(_REPOS)), max_size=25)


def _expected(
    prior: _Known | None, now: float, page: Changes | None
) -> tuple[bool, _Known]:
    """State the contract of one check without the collector's own code.

    Returns
    -------
    tuple
        Whether to publish, and the evidence that a success establishes.
    """
    if prior is None or now >= prior.deadline:
        kept = prior or _Known(0)
        return True, kept._replace(deadline=now + RECHECK_SECONDS)
    if page is None:
        return False, prior
    push = page.pushes[0] if page.pushes else prior.push
    is_new = push != prior.push
    deadline = now + RECHECK_SECONDS if is_new else prior.deadline
    return is_new, _Known(deadline, page.validator, push)


class _Model:
    """Run one collector beside its contract and compare them at each step."""

    def __init__(self) -> None:
        """Start with no known repository at time zero."""
        self.world = _World()
        self.collection = RoadmapCollection(self.world, self.world.publish)
        self.known: dict[str, _Known] = {}
        self.now = 0.0

    def retire(self, names: set[str]) -> None:
        """Forget a set of repositories, some of which may be unknown."""
        count = self.collection.retire(names.__contains__)
        assert count == len(names & self.known.keys()), "Count only known names."
        self.known = {k: seen for k, seen in self.known.items() if k not in names}

    def check(self, repository: str, elapsed: int) -> None:
        """Check one repository after some seconds have passed."""
        self.now += elapsed
        prior = self.known.get(repository)
        self.world.validators.clear()
        self.world.published = 0
        should_publish, after = _expected(prior, self.now, self.world.page)
        result = asyncio.run(self.collection.check(repository, self.now))
        assert self.world.published == should_publish, "Publish only when due."
        assert result is (self.world.is_published or not should_publish), (
            "Report only a failed publication."
        )
        if self.world.validators:
            assert prior is not None, "The first check needs no feed."
            assert self.world.validators == [prior.validator], "Resume the same page."
        if result:
            self.known[repository] = after


@given(steps=_STEPS)
def test_checkpoints_follow_only_confirmed_work(
    steps: list[tuple[str, int, Changes | None, bool] | set[str]],
) -> None:
    """A failure keeps the old evidence, and a retired repository starts afresh."""
    model = _Model()
    for step in steps:
        if isinstance(step, set):
            model.retire(step)
            continue
        repository, elapsed, model.world.page, model.world.is_published = step
        model.check(repository, elapsed)


@pytest.mark.parametrize(
    "name", [" guide.md", "guide.md ", "\u00a0guide.md", "sub\\guide.md"]
)
def test_an_ambiguous_name_is_never_suggested(name: str) -> None:
    """Padding or a backslash could make a prompt name a different file."""
    assert default_documents((name, "guide.md")) == ["docs/guide.md"], (
        "Offer only names that a reader can copy exactly."
    )


@given(names=st.permutations(("Z.md", "data.JSON", "Z.md", "a.html", "x-roadmap.md")))
def test_document_selection_is_stable(names: list[str]) -> None:
    """Ordering and duplicates cannot affect the suggested paths."""
    ignored = ("CONTENTS.md", "roadmap.md", "a/b.md", "a.txt", "a\nb.md", "a`b.md")
    assert default_documents((*names, *ignored)) == [
        "docs/Z.md",
        "docs/a.html",
        "docs/data.JSON",
    ], "Select only eligible direct files in path order."


_STEMS = st.text(alphabet="aB3./\\` \t\n\r\x00é", max_size=20)
_NAMES = st.one_of(
    st.text(max_size=32),
    st.sampled_from(["CONTENTS.md", "x-roadmap.md", "roadmap.MD", "guide.md"]),
    st.builds(str.__add__, _STEMS, st.sampled_from([".MD", ".Json", ".HTML", ".txt"])),
)


@given(names=st.lists(_NAMES, max_size=30).map(tuple))
def test_default_references_are_direct_and_stable(names: tuple[str, ...]) -> None:
    """Reordering or duplicating the listing cannot change eligible paths."""
    paths = default_documents(names)
    assert paths == sorted(set(paths)), "Offer each path once in sorted order."
    assert paths == default_documents(names[::-1] * 2), (
        "Ignore listing order and duplicates."
    )
    for path in paths:
        prefix, separator, name = path.partition("/")
        assert (prefix, separator) == ("docs", "/"), "Start at the docs directory."
        assert name.isprintable(), "Keep a single printable line."
        assert name == name.strip(), "Exclude surrounding whitespace."
        assert not set(name).intersection("/\\`"), "Only direct filenames are safe."
        folded = name.casefold()
        assert folded.endswith((".md", ".html", ".json")), "Require a supported format."
        assert not any(
            fnmatch.fnmatchcase(folded, pattern) for pattern in DOCUMENT_EXCLUSIONS
        ), "Respect exclusions."
