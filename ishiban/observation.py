"""Define read-only discovery and observation in Ishiban terms.

``SourcePorts`` pairs ``SessionCatalog`` and ``SessionObservation``. Discovery
returns a ``CataloguePage`` of ``DiscoveredSession`` rows. An attachment yields
a ``SourceDiagnostic`` or an ``Observation`` carrying a ``LifecycleEvent`` with
session and turn evidence. For example, a diagnostic consumes no sequence.

``ishiban.protocol`` validates Lody wire records. ``ishiban.lody_source``
implements both ports and converts validated events into these facts.
"""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import contextlib


class ProtocolError(ValueError):
    """A bounded source failure safe to report in collector health."""


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class PullRequestSummary:
    """Upstream association before independent repository enrichment."""

    url: str
    status: str = "unknown"
    # The upstream branch that implied this link, or None for Lody's own.
    inferred_from: str | None = None


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SessionStatus:
    """An explicitly supplied persisted status, if known."""

    type: str | None = None


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class DiscoveredSession:
    """Metadata and parent identity as observed by one catalogue read."""

    id: str
    machine_id: str = ""
    title: str = "Untitled session"
    is_archived: bool = False
    repo_full_name: str | None = None
    branch_name: str | None = None
    pull_requests: list[PullRequestSummary] = dc.field(default_factory=list)
    parent_session_id: str | None = None
    created_at: str | None = None
    last_message_at: int | float | None = None
    status: SessionStatus | None = None
    agent_config_id: str | None = None
    latest_user_msg_id: str | None = None


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class CataloguePage:
    """A partial page cannot replace the last complete sweep membership."""

    workspace_id: str
    sessions: list[DiscoveredSession]
    complete: bool = True
    ok: bool = True
    is_cached: bool = False

    def require_workspace(self, workspace_id: str) -> None:
        """Reject a foreign or inconsistent page before any source effects.

        For example, an empty partial page is valid for the expected workspace.

        Raises
        ------
        ProtocolError
            If the response failed or names ambiguous identities.
        """
        self.require_success()
        if self.workspace_id != workspace_id:
            message = "Catalogue belongs to a different workspace."
            raise ProtocolError(message)
        self._require_distinct_sessions()

    def require_success(self) -> None:
        """Reject a failed response even before resolving a workspace selector.

        Raises
        ------
        ProtocolError
            For example, a failed listing cannot denote an empty workspace.
        """
        if not self.ok or not self.workspace_id:
            message = "Catalogue response is not a successful workspace snapshot."
            raise ProtocolError(message)

    def _require_distinct_sessions(self) -> None:
        """Reject ambiguous membership, for example two rows for one ID.

        Raises
        ------
        ProtocolError
            If any ID is empty or appears twice in this page.
        """
        identities = {session.id for session in self.sessions}
        if "" in identities or len(identities) != len(self.sessions):
            message = "Catalogue has missing or duplicate session identities."
            raise ProtocolError(message)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class TurnEvidence:
    """Facts about one observed turn."""

    user_turn_id: str
    state: str
    assistant_turn_id: str | None = None
    duration_ms: int | None = None
    error: str | None = None


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SessionEvidence:
    """Activity and freshness, independent of workflow stage."""

    session_id: str
    machine_id: str
    title: str
    archived: bool
    state: str
    source: str
    freshness: str
    latest_turn: TurnEvidence | None
    active_turns: tuple[TurnEvidence, ...]


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class LifecycleEvent:
    """Validated source facts independent of provider framing and wire version."""

    stream_id: str
    sequence: int
    observed_at: int
    workspace_id: str
    type: str
    session_id: str | None = None
    session: SessionEvidence | None = None
    user_turn_id: str | None = None
    assistant_turn_id: str | None = None
    outcome: str | None = None
    duration_ms: int | None = None
    error: str | None = None


@dc.dataclass(frozen=True, slots=True)
class Observation:
    """Pair a lifecycle event with opaque original evidence for journal replay."""

    event: LifecycleEvent
    provenance: bytes | None = dc.field(default=None, repr=False)


@dc.dataclass(frozen=True, slots=True)
class SourceDiagnostic:
    """A bounded, sanitized headline outside the source sequence.

    ``is_rate_limited`` asks the collector to pause its own optional reads.
    """

    summary: str
    is_rate_limited: bool = False


class SessionCatalog(typ.Protocol):
    """Discover validated metadata without inferring deletion from omissions."""

    async def discover(self) -> CataloguePage:
        """Return the current page, including explicit completeness.

        A selector can be an alias. Consumers must call
        ``page.require_workspace(expected_id)`` with the canonical workspace
        before publishing the page.

        Raises
        ------
        ProtocolError
            On invalid evidence, including a failed or unnamed catalogue.
        OSError
            When the source cannot be reached or the transport fails.
        TimeoutError
            When a bounded source read exceeds its deadline.
        """
        ...


class OfflineCatalogue(typ.Protocol):
    """Read the source's own cache without contacting its provider."""

    async def __call__(self) -> CataloguePage:
        """Return cached metadata, which never proves that a refusal has ended.

        Raises
        ------
        ProtocolError
            On invalid evidence, including a failed or unnamed catalogue.
        OSError
            When the cache cannot be read.
        TimeoutError
            When the read exceeds its deadline.
        """
        ...


class SessionObservation(typ.Protocol):
    """Own a bounded stream with deterministic cancellation and teardown."""

    def __call__(
        self, workspace_id: str
    ) -> contextlib.AbstractAsyncContextManager[
        cabc.AsyncIterator[Observation | SourceDiagnostic]
    ]:
        """Attach a new stream scoped to the expected workspace.

        Raises
        ------
        ProtocolError
            On invalid evidence, including a foreign workspace.
        OSError
            When the source cannot be reached or the transport fails.
        TimeoutError
            When a bounded source read exceeds its deadline.
        """
        ...


@dc.dataclass(frozen=True, slots=True)
class SourcePorts:
    """Compose independent read capabilities for one source.

    A source without ``offline_catalogue`` gets no catalogue reads while its
    provider refuses it. They never fall back to ``catalogue``.
    """

    catalogue: SessionCatalog
    observation: SessionObservation
    offline_catalogue: OfflineCatalogue | None = None
