"""Run the activity use case with plain domain values and in-memory ports."""

import dataclasses as dc
from unittest import mock

import pytest

from ishiban.activity_resolution import (
    ActivityResolver,
    StoredActivity,
)
from ishiban.domain import ObservedSession, SessionProjection
from ishiban.session_read_results import ReadResult, ReadStatus


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [True, False])
async def test_activity_retains_catalogue_without_storage(*, cached: bool) -> None:
    """Only a fresh owner observation can replace the unknown activity state."""
    previous = SessionProjection(
        session_id="example",
        state="unknown",
        removed=True,
        basis=None,
        activity_revision=7,
        enrichment_revision=8,
        event_revision=9,
        message_revision=10,
        machine_id="catalogue-machine",
        title="catalogue",
        archived=True,
        last_evidence_generation=11,
    )
    replacement = dc.replace(previous, state="idle" if cached else "running")
    live = ObservedSession(
        "example",
        "new-machine",
        "reported",
        state="running",
        source="persisted",
        freshness="synced",
    )
    observe = mock.AsyncMock(return_value=ReadResult(ReadStatus.AVAILABLE, 7, live, 12))
    save = mock.AsyncMock(side_effect=lambda value: value)
    resolver = ActivityResolver[SessionProjection](
        workspace_id="local",
        projection=mock.AsyncMock(return_value=previous),
        facts=lambda view: view,
        restore=mock.AsyncMock(
            return_value=[StoredActivity(replacement if cached else previous, cached)]
        ),
        observe=observe,
        project=lambda _previous, update: update.facts,
        remember=save,
    )
    outcome = await resolver.resolve_and_remember_activity("example")
    assert outcome.projection == replacement, "Retain every independent catalogue fact."
    if cached:
        observe.assert_not_awaited()
        save.assert_not_awaited()
    else:
        observe.assert_awaited_once_with("example", previous)
        save.assert_awaited_once_with(replacement)
