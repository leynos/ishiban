"""Check progress when an unchanged catalogue interrupts each stale sweep."""

import typing as typ
from unittest import mock

import pytest
import storage_support
from stale_active_reader_support import seed_running_page, stub_reader_factory
from test_stale_active_regressions import _catalogue_row

from ishiban.stale_active_reconciler import StaleActiveOptions, StaleActiveReconciler

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.asyncio
async def test_repeated_catalogue_refresh_reaches_later_stale_session(
    tmp_path: pathlib.Path,
) -> None:
    """A later stale row should receive a read when early sweeps are revoked."""
    count = 8
    async with storage_support.opened_store(tmp_path) as store:
        generation = await seed_running_page(store, count)
        catalogue = [_catalogue_row(f"s-{index:03d}") for index in range(count)]
        read_ids: list[str] = []
        reconciler: StaleActiveReconciler

        def interrupt_on_first_read(session_id: str, _revision: int) -> None:
            """Refresh the same rows while one selected read is in flight."""
            read_ids.append(session_id)
            reconciler.note_catalogue(catalogue)

        reader = mock.AsyncMock(side_effect=interrupt_on_first_read)
        reconciler = StaleActiveReconciler(
            store,
            "leynos",
            StaleActiveOptions(reader_factory=stub_reader_factory(reader)),
        )
        reconciler.note_catalogue(catalogue)
        for _ in range(count):
            await reconciler.reconcile_once(generation)

    assert "s-007" in read_ids, (
        "Repeated revision changes must eventually probe later stale sessions."
    )
