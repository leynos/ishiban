"""Verify stateless recency paging and typed projection boundaries."""

import math
import typing as typ
from unittest import mock

import pytest
import test_collector_enrichment as support
from storage_support import opened_store

from ishiban.domain import CatalogueFacts, ConfirmedIdleFacts
from ishiban.enrichment_candidates import classify_confirmed_idle
from ishiban.enrichment_selection import recency_page
from ishiban.storage.enrichment_projections import typed_enrichment_projections

if typ.TYPE_CHECKING:
    from pathlib import Path


def _family_catalogue(*, include_solo: bool = False) -> list[CatalogueFacts]:
    """Build the root/child catalogue used by recency page tests.

    Returns
    -------
    list[CatalogueFacts]
        Unarchived, non-idle rows for the family, optionally including an
        unrelated solo session.
    """
    rows = [
        CatalogueFacts(
            session_id="root",
            is_archived=False,
            last_message_at=1_000,
            catalogue_idle=False,
        ),
        CatalogueFacts(
            session_id="child",
            is_archived=False,
            last_message_at=2_000,
            catalogue_idle=False,
            parent_session_id="root",
        ),
    ]
    if include_solo:
        rows.append(
            CatalogueFacts(
                session_id="solo",
                is_archived=False,
                last_message_at=3_000,
                catalogue_idle=False,
            )
        )
    return rows


def _store(projections: list[dict[str, object]]) -> mock.Mock:
    """Return a minimal store double serving one snapshot.

    Returns
    -------
    mock.Mock
        Store double whose snapshot read is asynchronous.
    """
    return mock.Mock(
        snapshot=mock.AsyncMock(return_value={"sessions": projections}),
    )


@pytest.mark.asyncio
async def test_recency_selection_is_stateless_and_returns_the_next_offset() -> None:
    """Repeated selection with the same offset must produce the same page."""
    projections: list[dict[str, object]] = [
        {"sessionId": "root", "state": "idle", "removed": False},
        {"sessionId": "child", "state": "unknown", "removed": False},
    ]
    catalogue = _family_catalogue()
    store = _store(projections)

    first = await recency_page(store, catalogue, start_at=0)
    second = await recency_page(store, catalogue, start_at=0)

    assert first == second, "Selection must not mutate hidden rotation offsets."
    assert first.next_offset == 64, "Recency rotation advances by its bound."
    recency_ids = {item.session_id for item in first.candidates}
    assert recency_ids == {"root", "child"}, (
        "Both family members belong to the recency page."
    )


@pytest.mark.asyncio
async def test_recency_page_uses_the_callers_explicit_start_offset() -> None:
    """A caller-supplied start offset controls selection without pager state."""
    projections: list[dict[str, object]] = [
        {"sessionId": f"s-{index}", "state": "idle", "removed": False}
        for index in range(3)
    ]
    catalogue = [
        CatalogueFacts(
            session_id=f"s-{index}",
            is_archived=False,
            last_message_at=float(index),
            catalogue_idle=False,
            parent_session_id="s-0" if index else None,
        )
        for index in range(3)
    ]
    store = _store(projections)

    first = await recency_page(store, catalogue, start_at=0)
    rotated = await recency_page(store, catalogue, start_at=1)

    assert [item.session_id for item in first.candidates] == [
        "s-2",
        "s-1",
        "s-0",
    ], "The first page orders unarchived recent sessions first."
    assert [item.session_id for item in rotated.candidates] == [
        "s-1",
        "s-0",
        "s-2",
    ], "The explicit start offset rotates the selected page."
    assert rotated.next_offset == 65, "The next offset advances from the caller's."


def test_typed_enrichment_projections_reject_malformed_recency_fields() -> None:
    """Malformed stored recency evidence must not enter pure comparison."""
    rows = [
        {
            "sessionId": "bad-id",
            "recencyActivityEventId": True,
            "recencyCheckedMessageAt": True,
        },
        {
            "sessionId": "negative",
            "recencyActivityEventId": -1,
            "recencyCheckedMessageAt": math.inf,
        },
        {
            "sessionId": "text",
            "recencyActivityEventId": "1",
            "recencyCheckedMessageAt": "time",
        },
        {
            "sessionId": "checked-null",
            "recencyActivityEventId": 2,
            "recencyCheckedMessageAt": None,
        },
    ]
    projections = {item.session_id: item for item in typed_enrichment_projections(rows)}

    assert projections["bad-id"].recency_activity_event_id is None, (
        "Boolean event ids must not enter typed projection comparisons."
    )
    assert projections["bad-id"].has_checked_message_at is False, (
        "A boolean recency timestamp must remain unchecked."
    )
    assert projections["bad-id"].checked_message_at is None, (
        "Rejected recency timestamps must be cleared."
    )
    assert projections["negative"].recency_activity_event_id is None, (
        "Negative event ids must not enter typed projection comparisons."
    )
    assert projections["negative"].checked_message_at is None, (
        "Non-finite recency timestamps must be cleared."
    )
    assert projections["text"].recency_activity_event_id is None, (
        "Text event ids must not enter typed projection comparisons."
    )
    assert projections["text"].has_checked_message_at is False, (
        "Text recency timestamps must remain unchecked."
    )
    assert projections["checked-null"].recency_activity_event_id == 2, (
        "A valid event id must survive recency validation."
    )
    assert projections["checked-null"].has_checked_message_at is True, (
        "An explicit null timestamp must mark the member checked."
    )
    assert projections["checked-null"].checked_message_at is None, (
        "An explicitly checked empty history keeps its null timestamp."
    )


@pytest.mark.parametrize(
    ("persisted_state", "has_active_turn", "expected"),
    [
        ("idle", False, True),
        ("idle", True, False),
        ("running", False, False),
        (None, False, False),
    ],
)
def test_classify_confirmed_idle_operates_on_domain_facts(
    persisted_state: str | None,
    *,
    has_active_turn: bool,
    expected: bool,
) -> None:
    """Idle policy consumes domain facts independent of transport shapes."""
    facts = ConfirmedIdleFacts(
        persisted_state=persisted_state,
        has_active_turn=has_active_turn,
    )
    assert classify_confirmed_idle(facts) is expected, (
        "Idle policy must agree with the domain fact table."
    )


@pytest.mark.asyncio
async def test_recency_page_alone_leaves_journal_and_projections_unchanged(
    tmp_path: Path,
) -> None:
    """Selecting a page must not append journal rows or change projections."""
    async with opened_store(tmp_path) as store:
        generation, cursor = await support._seed_family_and_solo(store)
        before_snapshot = await store.snapshot()
        before_child = await store.session_projection("child")
        catalogue = _family_catalogue(include_solo=True)
        page = await recency_page(store, catalogue, start_at=0)

        assert page.candidates, "The seeded family needs a recency page."
        assert await store.current_cursor() == cursor, (
            "Selecting candidates must not advance the journal cursor."
        )
        assert await store.events(after=cursor) == [], (
            "Selecting candidates must not append journal events."
        )
        assert await store.snapshot() == before_snapshot, (
            "Selecting candidates must leave every projection unchanged."
        )
        assert await store.session_projection("child") == before_child, (
            "Selecting candidates must leave the stored projection row unchanged."
        )
        assert generation > 0, "The fixture must start a committed generation."
