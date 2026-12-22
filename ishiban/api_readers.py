"""Compose HTTP session readers for the configured workspace.

The API supplies the legacy reader and may configure peer capabilities.
Collector wiring builds its own reader set independently of HTTP composition.
"""

import dataclasses as dc
import typing as typ

from ishiban.session_read_diagnostics import READ_EVENTS
from ishiban.session_reads import SessionReads
from ishiban.session_registry import LEGACY_PROVIDER

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban import session_read_ports
    from ishiban.board_navigation import NavigationPolicy, ReadOperation, SourceKey
    from ishiban.session_reads import ProviderReaders, ReadCapabilities


@dc.dataclass(frozen=True, slots=True)
class ApiReaders:
    """Bind one legacy selector and optional caller-owned provider ports."""

    workspace_slug: str | None = None
    providers: ProviderReaders = dc.field(default_factory=dict)
    navigation: cabc.Mapping[SourceKey, NavigationPolicy] = dc.field(
        default_factory=dict
    )

    def operations(self, key: SourceKey) -> tuple[ReadOperation, ...]:
        """Describe peer reads without invoking a provider.

        Returns
        -------
        tuple
            For example, a background-only reader has no board operations.
        """
        ports = self.providers.get(key)
        if ports is None:
            return ()
        offered: list[ReadOperation] = []
        if ports.activity is not None:
            offered.append("activity")
        if ports.agent is not None:
            offered.append("agent")
        if ports.recency is not None:
            offered.append("recency")
        if ports.history is not None:
            offered.append("history")
        return tuple(offered)

    def bind(
        self, queries: session_read_ports.SessionQueries, legacy: ReadCapabilities
    ) -> SessionReads:
        """Retain the CLI as the sole owner of legacy sessions.

        Returns
        -------
        SessionReads
            For example, an empty configuration routes only legacy reads.
        """
        key = (LEGACY_PROVIDER, queries.workspace_id)
        return SessionReads(
            queries, {**self.providers, key: legacy}, events=READ_EVENTS
        )
