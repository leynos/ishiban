"""Verify what a poll's readers may accept, and when its second read starts."""

import asyncio
import typing as typ
from unittest import mock

import msgspec
import pytest
import storage_support
from lody_process_support import create_fake_lody
from quiet_collector_support import poll_to_horizon
from quiet_poll_support import VirtualTime
from test_peer_native_status import _publish
from test_quiet_poll_end_to_end import HOUR_SECONDS, UNKNOWN_RESPONSE, _entry
from test_quiet_poll_permits import _store_session

from ishiban import collector_wiring
from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_polls import paced_idle_reader
from ishiban.domain import IdleStatusOutcome
from ishiban.enrichment_candidates import UnknownActivityCandidate
from ishiban.provider_enrichment import ProviderEnrichment
from ishiban.provider_sweep import provider_sweep
from ishiban.quiet_queue import PollOutcome
from ishiban.read_pacer import READ_INTERVAL_SECONDS
from ishiban.session_reads import ReadCapabilities, SessionReads
from ishiban.storage.poll_facts import PollFacts
from ishiban.storage.session_queries import session_queries

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.quiet_queue import SessionActivity

FIRST_READ_SECONDS = 7.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("freshness", "expected"),
    [
        pytest.param("synced", PollOutcome.SETTLED, id="synced"),
        pytest.param("unavailable", PollOutcome.FAILED, id="stale"),
    ],
)
async def test_a_peers_final_unknown_answer_ends_its_polls(
    tmp_path: pathlib.Path, freshness: str, expected: PollOutcome
) -> None:
    """The real read boundary must let a provider say that it does not know."""
    answer = msgspec.structs.replace(
        storage_support.observed_session(state="unknown"), freshness=freshness
    )
    reader = mock.AsyncMock(return_value=answer)
    async with storage_support.opened_store(tmp_path) as store:
        public = await _publish(store, [])
        providers = {("peer", "remote"): ReadCapabilities(activity=reader)}
        reads = SessionReads(session_queries(store), providers)
        scope = await provider_sweep(reads, public)
        assert scope is not None, "Admit the live peer."
        route = ProviderEnrichment(scope, mock.Mock())
        result = await route.activity(UnknownActivityCandidate(public, 0))
    reader.assert_awaited_once()
    assert result.outcome == expected, "Only a synced answer is final."
    assert result.commits == 0, "Unknown activity cannot supply a new state."


def test_an_idle_confirmation_waits_for_its_own_slot() -> None:
    """The second process keeps its distance from the end of the first."""
    time = VirtualTime()
    pacer = time.pacer()
    answer = IdleStatusOutcome(is_idle=True)
    starts: list[float] = []

    async def read(_session_id: str) -> IdleStatusOutcome:
        """Note when the process would start.

        Returns
        -------
        IdleStatusOutcome
            One fixed answer.
        """
        await asyncio.sleep(0)
        starts.append(time.now)
        return answer

    async def poll() -> IdleStatusOutcome:
        """Observe for a while, and then ask for the confirmation.

        Returns
        -------
        IdleStatusOutcome
            What the paced reader passed on.
        """
        await pacer.wait_ready()
        pacer.try_start()
        await time.sleep(FIRST_READ_SECONDS)
        return await paced_idle_reader(read, pacer)("s1")

    assert asyncio.run(poll()) is answer, "Pass the answer on unchanged."
    assert starts == [2 * READ_INTERVAL_SECONDS + FIRST_READ_SECONDS], (
        "Start one interval after the first read ended."
    )


@pytest.mark.asyncio
async def test_the_collector_paces_its_idle_confirmation(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The production wiring must not start both processes at once."""
    time = VirtualTime()
    response = UNKNOWN_RESPONSE.replace('"state": "unknown"', '"state": "running"')
    executable, calls = create_fake_lody(tmp_path / "bin", response)
    admitted: list[float] = []
    confirmed: list[float] = []
    observe = PollFacts.observe

    async def admit(facts: PollFacts, session_id: str) -> SessionActivity | None:
        """Note the last check before the observation's process starts.

        Returns
        -------
        SessionActivity or None
            The stored facts.
        """
        admitted.append(time.now)
        return await observe(facts, session_id)

    async def confirm(*_args: object, **_options: object) -> IdleStatusOutcome:
        """Replace the status command and note its start.

        Returns
        -------
        IdleStatusOutcome
            Confirmed idle.
        """
        await asyncio.sleep(0)
        confirmed.append(time.now)
        return IdleStatusOutcome(is_idle=True)

    monkeypatch.setattr(PollFacts, "observe", admit)
    monkeypatch.setattr(collector_wiring, "read_confirmed_idle_status", confirm)
    async with storage_support.opened_store(tmp_path) as store:
        generation = await _store_session(store, "running")
        collector = Collector.primary(
            store,
            "w1",
            options=CollectorOptions(
                github=False,
                executable=str(executable),
                poll_pacer=time.pacer_until(HOUR_SECONDS / 3),
            ),
        )
        collector.generation = generation
        collector.live_background.note_catalogue({"s1": _entry("s1")})
        collector.stale_active.note_catalogue(frozenset({"s1"}))
        await poll_to_horizon(collector)
    assert calls.exists(), "The observation must run first."
    assert confirmed, "The contradiction must be confirmed."
    assert confirmed[0] - admitted[0] >= READ_INTERVAL_SECONDS, (
        "Give the second process its own slot."
    )
