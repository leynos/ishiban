"""Check which repositories a roadmap read may serve, and its storage failures."""

import logging
import sqlite3
import typing as typ
from unittest import mock

import pytest
from diagnostic_assertions import assert_warning_contract
from sqlalchemy import exc as sa_exc
from studio_support import linked_reader, studio_service

from ishiban.studio_lody import SyncOutcome
from ishiban.studio_responses import ReadableRepositories, access_evidence
from ishiban.studio_roadmap import RoadmapRead, Roadmaps
from tests import studio_roadmap_support as support

if typ.TYPE_CHECKING:
    import pathlib

_FAILED = SyncOutcome(freshness="stale", error_category="cli")


def test_refused_repositories_are_not_readable() -> None:
    """An unchecked repository stays readable until GitHub refuses it."""
    statuses: dict[str, str] = {
        f"a/{status}": status
        for status in ("accessible", "unknown", "not_installed", "suspended")
    }
    linked = ReadableRepositories.from_statuses(statuses, None, None)
    assert linked.names == {"a/accessible", "a/unknown"}, "Drop only refusals."


@pytest.mark.parametrize(
    ("links", "is_known"),
    [
        (None, True),
        (SyncOutcome(freshness="refreshed"), True),
        (_FAILED, False),
    ],
)
def test_absence_is_known_only_after_lody_answers(
    links: SyncOutcome | None, *, is_known: bool
) -> None:
    """A failed link read cannot prove that a repository is unlinked."""
    linked = ReadableRepositories(frozenset(), links, _FAILED)
    assert linked.is_known is is_known, "Judge absence by the link read alone."


@pytest.mark.parametrize(
    ("category", "owners", "covered"),
    [
        (None, frozenset(), {"a/x", "b/y"}),
        ("partial", frozenset({"b"}), {"a/x"}),
        ("partial", frozenset(), set()),
        ("upstream", frozenset(), set()),
    ],
)
def test_partial_access_covers_only_owners_known_to_be_verified(
    category: str | None, owners: frozenset[str], covered: set[str]
) -> None:
    """A partial result that lost its owners during backoff vouches for none."""
    access = SyncOutcome(
        freshness="stale", error_category=category, unverified_owners=owners
    )
    evidence = access_evidence(SyncOutcome(freshness="cached"), access)
    assert {name for name in ("a/x", "b/y") if evidence.covers(name)} == covered, (
        "Trust an access status only when GitHub confirmed its owner."
    )


@pytest.mark.asyncio
async def test_failed_access_check_makes_the_roadmap_unavailable(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Storage can fail before the roadmap reader has started."""
    service = studio_service(tmp_path / "cache", linked_reader("leynos/ishiban"))
    failure = sa_exc.OperationalError("SELECT 1", {}, Exception("disk I/O"))
    try:
        with (
            caplog.at_level(logging.WARNING),
            mock.patch(
                "ishiban.studio_service.repository_statuses", side_effect=failure
            ),
        ):
            result = await service.get_roadmap("leynos/ishiban", refresh=False)
    finally:
        await service.close()
    assert result.status == "unavailable", "Report a retryable failure."
    message = "Studio roadmap read unavailable category=storage"
    assert_warning_contract(
        caplog,
        [("ishiban.studio_roadmap", message)],
        secrets=["leynos/ishiban", "disk I/O"],
    )


@pytest.fixture
def damage() -> sa_exc.DatabaseError:
    """Model corruption at either boundary of a roadmap read.

    Returns
    -------
    DatabaseError
        The SQLite corruption code wrapped by SQLAlchemy.
    """
    original = sqlite3.DatabaseError("scripted")
    original.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
    return sa_exc.DatabaseError("SELECT 1", {}, original)


@pytest.mark.asyncio
async def test_damaged_cache_reaches_the_rebuild(
    tmp_path: pathlib.Path, damage: sa_exc.DatabaseError
) -> None:
    """The reader reports damage to its caller, which replaces the cache."""
    service = studio_service(tmp_path / "cache", linked_reader("leynos/ishiban"))
    reader = Roadmaps("w", service.cache, support.ScriptedExporter())
    try:
        await service.initialize()
        with (
            mock.patch(
                "ishiban.studio_roadmap.SharedPublications.lookup", side_effect=damage
            ),
            pytest.raises(sa_exc.DatabaseError),
        ):
            await support.read_roadmap(
                reader, support.scripted_github(support.head_frame())
            )
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_service_retries_roadmap_after_damage(
    tmp_path: pathlib.Path, damage: sa_exc.DatabaseError
) -> None:
    """The service must replace the damaged cache and repeat the read."""
    service = studio_service(tmp_path / "cache", linked_reader("leynos/ishiban"))
    expected = RoadmapRead("unavailable")
    try:
        await service.initialize()
        engine = service.cache.engine
        with mock.patch.object(
            Roadmaps, "refresh", side_effect=[damage, expected]
        ) as refresh:
            result = await service.get_roadmap("leynos/ishiban", refresh=True)
        assert result is expected, "Return the retry result."
        assert refresh.await_count == 2, "Retry the roadmap once."
        assert service.cache.engine is not engine, "Replace the damaged cache."
    finally:
        await service.close()
