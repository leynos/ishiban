"""Verify the poll's routing and its outcome store without a collector."""

import dataclasses as dc
import typing as typ
from unittest import mock

import pytest
from quiet_poll_support import HorizonError, VirtualTime

from ishiban.collector_polls import GenerationPolls, PollGeneration
from ishiban.domain import StorageUnavailableError
from ishiban.quiet_polls import (
    PollPorts,
    PollReport,
    QuietPoller,
    QuietScan,
    UnsavedOutcome,
)
from ishiban.quiet_queue import PollKind, PollOutcome, QuietSession, SessionActivity

if typ.TYPE_CHECKING:
    from ishiban.session_reads import GenerationReads


def _session(kind: PollKind) -> QuietSession:
    """Describe one idle session that needs ``kind``.

    Returns
    -------
    QuietSession
        A session named ``s1``.
    """
    activity = SessionActivity(state="idle", turn=None, last_message_at=None)
    return QuietSession(session_id="s1", activity=activity, kind=kind)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_scope", [False, True], ids=["direct", "owner-reads"])
@pytest.mark.parametrize("is_news", [False, True], ids=["unchanged", "changed"])
@pytest.mark.parametrize("kind", list(PollKind))
async def test_each_kind_of_poll_asks_one_service(
    kind: PollKind, *, is_news: bool, has_scope: bool
) -> None:
    """A poll starts one service, with this generation's own readers."""
    expected = PollOutcome.CHANGED if is_news else PollOutcome.UNCHANGED
    scope = typ.cast("GenerationReads", mock.Mock()) if has_scope else None
    services = mock.Mock()
    services.enrich_session = mock.AsyncMock(return_value=expected)
    services.reconcile_session = mock.AsyncMock(return_value=is_news)
    services.probe = mock.AsyncMock(return_value=is_news)
    generation = PollGeneration(
        number=3, persist_native=mock.Mock(), readers=mock.Mock(), scope=scope
    )
    polls = GenerationPolls(
        live_background=services,
        stale_active=services,
        enrichment=services,
        generation=generation,
        activity_reader=mock.sentinel.activity,
        repair_reader=mock.sentinel.repair,
    )
    calls = {
        PollKind.ACTIVITY: mock.call.enrich_session(
            "s1", 3, readers=mock.sentinel.activity, scope=scope
        ),
        PollKind.REPAIR: mock.call.reconcile_session(
            "s1", 3, reader=mock.sentinel.repair
        ),
        PollKind.BACKGROUND: mock.call.probe(
            "s1",
            generation.persist_native,
            owner_reads=None if scope is None else scope.reads,
        ),
    }
    assert await polls.read(_session(kind)) is expected, "Report what was learned."
    assert services.mock_calls == [calls[kind]], "Start no other service."


@pytest.mark.asyncio
async def test_an_outcome_is_offered_until_storage_accepts_it() -> None:
    """An outage keeps the outcome, and a success forgets it."""
    unsaved = UnsavedOutcome()
    record = mock.AsyncMock(side_effect=[StorageUnavailableError, None])
    await unsaved.save(record)
    record.assert_not_awaited()

    session = _session(PollKind.BACKGROUND)
    unsaved.hold(session, PollOutcome.SETTLED)
    with pytest.raises(StorageUnavailableError):
        await unsaved.save(record)
    for _ in range(2):
        await unsaved.save(record)
    expected = [mock.call(session, PollOutcome.SETTLED)] * 2
    assert record.await_args_list == expected, "Retry once, and then stop."


@pytest.mark.asyncio
async def test_poll_ports_can_collect_a_report_without_logging() -> None:
    """A consumer can inspect the outcome without a diagnostic logger."""
    time = VirtualTime()
    poller = QuietPoller(time.pacer_until(20))
    session = dc.replace(_session(PollKind.ACTIVITY), changed_at=0)
    reports: list[PollReport] = []
    ports = PollPorts(
        scan=mock.AsyncMock(return_value=QuietScan([session], 86_400_000)),
        read=mock.AsyncMock(return_value=PollOutcome.SETTLED),
        observe=mock.AsyncMock(),
        record=mock.AsyncMock(),
        report=reports.append,
    )
    with pytest.raises(HorizonError):
        await poller.run(ports)
    assert [report.outcome for report in reports] == [PollOutcome.SETTLED], (
        "Deliver the one completed read to the injected reporter."
    )
