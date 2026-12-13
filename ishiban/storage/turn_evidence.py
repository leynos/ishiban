"""Read-only access to retained turn evidence for the session viewer.

``Store`` exposes this as ``store.turn_evidence`` in the same way as
``store.enrichment``, so history reads keep their own boundary without adding
another public method to the journal store. Reuse it only for exact-ID turn
lookups made by the session history reader.
"""

import dataclasses as dc
import typing as typ

from ishiban.storage.reader import TurnEvidenceScope, read_turn_evidence

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncEngine


@dc.dataclass(frozen=True, slots=True)
class StoreTurnEvidence:
    """Bind one workspace's journal engine to bounded turn-evidence reads."""

    engine: AsyncEngine
    workspace_id: str
    require_initialized: cabc.Callable[[], None]

    async def read(
        self, session_id: str, revision: int, turn_ids: frozenset[str]
    ) -> tuple[dict[str, dict[str, object]], list[str]]:
        """Read bounded historical turn facts for exact selected author IDs.

        For example, ``await store.turn_evidence.read("s1", 4, frozenset({"t1"}))``
        returns the public facts for turn ``t1`` at revision 4.

        Returns
        -------
        tuple[dict[str, dict[str, object]], list[str]]
            Matching public turn facts and ambiguous IDs, without message text.
        """
        self.require_initialized()
        scope = TurnEvidenceScope(self.workspace_id, session_id, revision)
        async with self.engine.connect() as connection, connection.begin():
            return await read_turn_evidence(connection, scope, turn_ids)
