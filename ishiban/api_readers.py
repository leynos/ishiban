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
    from ishiban import session_read_ports
    from ishiban.session_reads import ProviderReaders, ReadCapabilities


@dc.dataclass(frozen=True, slots=True)
class ApiReaders:
    """Bind one legacy selector and optional caller-owned provider ports."""

    workspace_slug: str | None = None
    providers: ProviderReaders = dc.field(default_factory=dict)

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
