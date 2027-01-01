"""Find agent labels that Ishiban already holds, without starting Lody.

The journal records which configuration each session uses. Studio's cache
records what each configuration is called. Together they answer most inspector
requests. Neither is evidence about activity, recency or removal.
"""

import dataclasses as dc
import typing as typ

from ishiban.domain import StorageUnavailableError
from ishiban.session_agent import AgentSources, SessionAgentDetails
from ishiban.storage.remote_cache_lody_readers import read_cached_config_label

if typ.TYPE_CHECKING:
    from ishiban.session_read_ports import SessionQueries
    from ishiban.session_show import SessionShowReader
    from ishiban.storage.remote_cache_lody_readers import (
        ConfigurationLabel,
        LabelCache,
    )

# Names change rarely, and the inspector shows them only as labels.
MAX_LABEL_AGE_SECONDS = 86_400


@dc.dataclass(frozen=True, slots=True)
class LocalAgentEvidence:
    """Read one workspace's observed assignments and cached labels."""

    queries: SessionQueries
    studio: LabelCache

    async def assignment(self, session_id: str) -> str | None:
        """Return the configuration that the latest catalogue row names.

        Returns
        -------
        str or None
            None for a removed session, an old journal row or a failed read.
        """
        try:
            projection = await self.queries.projection(session_id)
        except StorageUnavailableError:
            return None
        if projection is None or projection.removed:
            return None
        return projection.agent_config_id

    async def label(self, config_id: str) -> ConfigurationLabel | None:
        """Return a label from a complete Studio snapshot of the last day.

        Returns
        -------
        ConfigurationLabel or None
            A miss never means that the configuration does not exist.
        """
        return await read_cached_config_label(
            self.studio,
            (self.queries.workspace_id, config_id),
            max_age_seconds=MAX_LABEL_AGE_SECONDS,
        )


def agent_reader(
    queries: SessionQueries,
    studio: LabelCache,
    selector: str,
    shows: SessionShowReader,
) -> SessionAgentDetails:
    """Bind the one reader that HTTP and MCP share to its local evidence.

    Returns
    -------
    SessionAgentDetails
        A reader that starts Lody only for facts these sources lack.
    """
    return SessionAgentDetails(
        queries.workspace_id,
        selector,
        sources=AgentSources(shows, LocalAgentEvidence(queries, studio)),
    )
