"""Shared collector construction for storage-backed recovery tests."""

import typing as typ

from ishiban.collector import Collector, CollectorOptions

if typ.TYPE_CHECKING:
    from ishiban.storage import Store


async def collector_for_store(store: Store) -> Collector:
    """Return a collector whose generation matches the store's next cursor.

    Returns
    -------
    Collector
        A GitHub-disabled collector bound to the supplied store.
    """
    collector = Collector.primary(
        store, "leynos", options=CollectorOptions(github=False)
    )
    collector.generation = await store.begin_generation()
    return collector
