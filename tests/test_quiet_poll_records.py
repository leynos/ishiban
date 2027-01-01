"""Keep what a completed poll learned through a storage outage."""

import typing as typ

import msgspec
import pytest
from lody_process_support import create_fake_lody
from quiet_collector_support import scan_and_poll
from storage_support import opened_store
from test_quiet_poll_end_to_end import (
    HOUR_SECONDS,
    STATUS_RESPONSE,
    UNKNOWN_RESPONSE,
    _entry,
    _seed,
)
from test_quiet_turn_checks import CHECK_HORIZON_SECONDS, _observe_turn

from ishiban.domain import StorageUnavailableError
from ishiban.live_background_probe import epoch_ms
from ishiban.storage import poll_facts

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.domain import CatalogueEntry
    from ishiban.storage import Store


class _Case(typ.NamedTuple):
    """One kind of answer that a restarted collector must still know."""

    prepare: cabc.Callable[[Store], cabc.Awaitable[CatalogueEntry]]
    response: str
    command: str
    horizon: float


def _fail_once(monkeypatch: pytest.MonkeyPatch, command: str) -> list[bool]:
    """Make one storage command fail on its first call only.

    Returns
    -------
    list[bool]
        Whether each call reached storage, in order.
    """
    save: cabc.Callable[..., cabc.Awaitable[object]] = getattr(poll_facts, command)
    attempts: list[bool] = []

    async def write(*args: object) -> object:
        """Refuse the first write, as a locked database does.

        Returns
        -------
        object
            The real command's result.

        Raises
        ------
        StorageUnavailableError
            On the first call.
        """
        attempts.append(bool(attempts))
        if len(attempts) == 1:
            raise StorageUnavailableError
        return await save(*args)

    monkeypatch.setattr(poll_facts, command, write)
    return attempts


async def _store_unknown(store: Store) -> CatalogueEntry:
    """Store a session whose state nobody knows.

    Returns
    -------
    CatalogueEntry
        Its catalogue entry.
    """
    entry = _entry("s1")
    await store.catalogue(entry, 1)
    return entry


async def _store_finished_turn(store: Store) -> CatalogueEntry:
    """Store a session whose turn has just ended.

    Returns
    -------
    CatalogueEntry
        Its catalogue entry.
    """
    entry = msgspec.structs.replace(_entry("s1"), last_message_at=epoch_ms())
    await _seed(store, {"s1": entry})
    await _observe_turn(store, 2, 1, state="running")
    await _observe_turn(store, 3, 1, state="idle")
    return entry


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        _Case(_store_unknown, UNKNOWN_RESPONSE, "save_settled", HOUR_SECONDS),
        _Case(
            _store_finished_turn,
            STATUS_RESPONSE,
            "save_checked_turn",
            CHECK_HORIZON_SECONDS,
        ),
    ],
    ids=["settled-answer", "checked-turn"],
)
async def test_an_outage_after_a_read_loses_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, case: _Case
) -> None:
    """Write the record again after the outage instead of reading again."""
    executable, calls = create_fake_lody(tmp_path / "bin", case.response)
    attempts = _fail_once(monkeypatch, case.command)
    async with opened_store(tmp_path) as store:
        await store.begin_generation()
        entry = await case.prepare(store)
        for _ in range(2):
            await scan_and_poll(store, executable, entry, horizon=case.horizon)
    assert attempts == [False, True], "Retry the write once, and then stop."
    assert len(calls.read_text("utf-8").splitlines()) == 1, "Never repeat the read."
