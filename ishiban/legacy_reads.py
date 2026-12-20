"""Select the original live reader only for its durable owner."""

import typing as typ

from sqlalchemy.exc import SQLAlchemyError

from ishiban.session_registry import belongs_to_legacy

if typ.TYPE_CHECKING:
    from ishiban.storage import Store


async def legacy_reader_for[Reader](
    store: Store, session_id: str, reader: Reader
) -> Reader | None:
    """Resolve a read capability without falling back after a storage failure.

    Returns
    -------
    Reader or None
        For example, a retired owner retains its projection but has no reader.
    """
    try:
        owned = await belongs_to_legacy(store.registry, store.workspace_id, session_id)
    except SQLAlchemyError:
        return None
    return reader if owned else None
