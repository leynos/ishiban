"""Keep a session due when its poll could not start a read."""

import asyncio
import dataclasses as dc
import typing as typ
from unittest import mock

import msgspec
import pytest
from quiet_collector_support import poll_to_horizon
from quiet_poll_support import VirtualTime
from storage_support import EventOptions, envelope, observed_session, opened_store
from test_collector_enrichment import _catalogue_entry
from test_quiet_poll_end_to_end import HOUR_MS
from test_quiet_polls import _FinishedError, _lody, _messages

from ishiban.collector import Collector, CollectorOptions
from ishiban.domain import Turn
from ishiban.live_background_probe import epoch_ms
from ishiban.quiet_polls import PollPorts
from ishiban.quiet_queue import BASE_WAIT_SECONDS, PROMPT_WAIT_SECONDS, PollOutcome
from ishiban.session_reads import ReadCapabilities
from ishiban.session_registry import ExternalSessionRef

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.domain import CatalogueEntry
    from ishiban.storage import Store

HORIZON_SECONDS = 2 * BASE_WAIT_SECONDS


async def _finish_old_peer_turn(store: Store) -> CatalogueEntry:
    """Store a peer session whose turn ended live behind an old message.

    Returns
    -------
    CatalogueEntry
        The entry under its public ID.
    """
    journal = store.journal("peer", upstream_workspace="remote")
    generation = await journal.begin_generation()
    ids = await store.registry.bind(ExternalSessionRef("peer", "remote", "s1"))
    entry = msgspec.structs.replace(
        _catalogue_entry(ids.session_id), last_message_at=epoch_ms() - 48 * HOUR_MS
    )
    await journal.catalogue(entry, generation)
    states = (("running", "running"), ("idle", "completed"))
    for sequence, (state, turn_state) in enumerate(states, start=1):
        turn = Turn(user_turn_id="t1", state=turn_state)
        session = observed_session(state=state, latest_turn=turn)
        event = envelope(sequence, options=EventOptions(session=session))
        await journal.ingest(
            msgspec.structs.replace(event, workspace_id="remote"), generation
        )
    return entry


@pytest.mark.asyncio
async def test_a_turn_keeps_its_check_while_its_provider_is_away(
    tmp_path: pathlib.Path,
) -> None:
    """A provider without a generation must not use up the one check."""
    time = VirtualTime()
    read_at: list[float] = []

    async def read(_session_id: str, _revision: int) -> bool:
        """Note when the provider was asked.

        Returns
        -------
        bool
            No background work.
        """
        await asyncio.sleep(0)
        read_at.append(time.now)
        return False

    options = CollectorOptions(
        github=False,
        poll_pacer=time.pacer_until(HORIZON_SECONDS),
        provider_readers={("peer", "remote"): ReadCapabilities(background=read)},
    )
    async with opened_store(tmp_path) as store:
        entry = await _finish_old_peer_turn(store)
        collector = Collector.primary(store, "workspace", options=options)
        collector.generation = await store.begin_generation()
        collector.live_background.note_catalogue({entry.session_id: entry})
        async with collector._read_scope() as scope:
            real = scope.reads.queries

            async def generation(owner: ExternalSessionRef) -> int | None:
                """Hide the provider's generation until the first poll is over.

                Returns
                -------
                int or None
                    None while the provider is away.
                """
                is_away = time.now < BASE_WAIT_SECONDS
                return None if is_away else await real.generation(owner)

            queries = dc.replace(real, generation=generation)
            reads = dc.replace(scope.reads, queries=queries)
            await poll_to_horizon(collector, dc.replace(scope, reads=reads))
    assert len(read_at) == 1, "Check the turn once, after the provider returns."
    assert read_at[0] >= PROMPT_WAIT_SECONDS + BASE_WAIT_SECONDS, (
        "Wait before trying a missing provider again."
    )


def test_a_poll_without_a_read_is_logged_as_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An operator can tell a skipped poll from an answer without news."""
    lody = _lody([], sessions=1)
    record = mock.AsyncMock()
    read = mock.AsyncMock(return_value=PollOutcome.UNCHANGED)
    with pytest.raises(_FinishedError):
        asyncio.run(lody.poller.run(PollPorts(lody.scan, read, lody.observe, record)))
    first = _messages(caplog)[0]
    assert "outcome=skipped" in first, "Name the skipped poll."
    assert first.endswith("wait_seconds=600"), "Show the back-off."
    assert record.await_args == mock.call(mock.ANY, PollOutcome.SKIPPED), (
        "Tell storage that nothing was learned."
    )
