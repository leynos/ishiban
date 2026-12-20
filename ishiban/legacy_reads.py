"""Select the original live reader through the Store's durable session registry.

The HTTP routes preserve their unavailable payloads for failed lookups while
distinguishing a storage outage from an ordinary absent or retired owner.
"""

import logging
import typing as typ

from sqlalchemy.exc import SQLAlchemyError

from ishiban.diagnostics import identity_tag
from ishiban.session_registry import belongs_to_legacy
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    from ishiban.storage import Store

LOGGER = logging.getLogger(__name__)


async def legacy_reader_for[Reader](
    store: Store, session_id: str, reader: Reader
) -> Reader | None:
    """Resolve a read capability without falling back after a storage failure.

    Returns
    -------
    Reader or None
        For example, a retired owner retains its projection but has no reader.

    Raises
    ------
    StorageUnavailableError
        If the registry cannot determine ownership.
    """
    try:
        owned = await belongs_to_legacy(store.registry, store.workspace_id, session_id)
    except SQLAlchemyError as error:
        LOGGER.warning(
            "operation=legacy_reader_for category=storage query=session_binding.owner "
            "error=%.64s workspace_tag=%s session_tag=%s",
            type(error).__name__,
            identity_tag(store.workspace_id),
            identity_tag(session_id),
        )
        message = "Session ownership unavailable."
        raise StorageUnavailableError(message) from error
    return reader if owned else None
