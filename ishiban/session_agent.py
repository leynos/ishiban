"""Load agent configuration labels on demand from Lody session metadata."""

import asyncio
import collections
import dataclasses as dc
import time
import typing as typ

import msgspec

from ishiban.cache_entries import fresh_cache_entry, remember_cache_entry
from ishiban.domain import AgentDetails as AgentDetails
from ishiban.domain import SessionShowMetadata
from ishiban.lody import ReadLimits
from ishiban.lody_admission import DeferredError
from ishiban.lody_usage import note_reuse
from ishiban.protocol import ProtocolError
from ishiban.session_show import SessionShowReader, read_show
from ishiban.storage.remote_cache_lody_readers import ConfigurationLabel

if typ.TYPE_CHECKING:
    from ishiban.agent_evidence import LocalAgentEvidence

MAX_CACHE_ENTRIES = 128
SUCCESS_CACHE_SECONDS = 300.0
LABEL_CACHE_SECONDS = 3600.0
FAILURE_CACHE_SECONDS = 30.0
CONFIG_TIMEOUT_SECONDS = 30.0
MAX_AGENT_BYTES = 1_048_576
MAX_CONFIGURATION_ID_LENGTH = 256
MAX_CONFIGURATION_NAME_LENGTH = 512


class _AgentConfig(msgspec.Struct, rename="camel"):
    """Decode only configuration identity and its display name."""

    id: str
    name: str
    agent_type: str | None = None


class _AgentConfigShowResponse(msgspec.Struct, rename="camel"):
    """Decode the bounded envelope returned by agent-config show."""

    ok: bool
    workspace_id: str
    agent_config: _AgentConfig


class _LabelEntry(typ.NamedTuple):
    """Hold a label, or a recent failure to read one, until it expires."""

    expires_at: float
    label: ConfigurationLabel | None


class _ShowEntry(typ.NamedTuple):
    """Hold one session's verified metadata, or a recent failure."""

    expires_at: float
    session: SessionShowMetadata | None


def _is_usable(config_id: str | None) -> typ.TypeIs[str]:
    """Reject an absent or overlong identifier.

    Returns
    -------
    bool
        For example, an empty identifier is not usable.
    """
    return bool(config_id) and len(config_id) <= MAX_CONFIGURATION_ID_LENGTH


def _monotonic_time() -> float:
    """Return monotonic seconds for cache expiry.

    Returns
    -------
    float
        Monotonic seconds suitable for measuring elapsed time.
    """
    return time.monotonic()


@dc.dataclass(frozen=True, slots=True)
class AgentSources:
    """Name the optional readers that an agent lookup shares with others.

    ``shows`` serves session metadata to the rest of the API. ``evidence``
    holds local facts to consult before starting Lody.
    """

    shows: SessionShowReader | None = None
    evidence: LocalAgentEvidence | None = None


class SessionAgentDetails:
    """Read a session's agent labels with one serialized CLI pipeline.

    For example, concurrent reads for one session share the result cached by
    the first complete session and configuration lookup.
    """

    def __init__(
        self,
        workspace_id: str,
        selector: str,
        executable: str = "lody",
        sources: AgentSources | None = None,
    ) -> None:
        """Bind metadata reads to a workspace and CLI selector.

        Parameters
        ----------
        workspace_id : str
            Expected workspace identity returned by both Lody commands.
        selector : str
            Workspace selector passed as one CLI argument.
        executable : str, default ``"lody"``
            Lody executable or a test executable path.
        sources : AgentSources, optional
            Shared readers to use in place of private ones.
        """
        sources = sources or AgentSources()
        self._evidence = sources.evidence
        self._workspace_id = workspace_id
        self._selector = selector
        self._executable = executable
        self._show_reader = sources.shows or SessionShowReader(
            workspace_id, selector, executable
        )
        self._lock = asyncio.Lock()
        self._shows: collections.OrderedDict[tuple[str, int], _ShowEntry] = (
            collections.OrderedDict()
        )
        # Labels belong to the workspace, so every session shares them.
        self._labels: collections.OrderedDict[str, _LabelEntry] = (
            collections.OrderedDict()
        )

    async def read(self, session_id: str, basis: int = 0) -> AgentDetails | None:
        """Return agent labels without requesting or retaining secret fields.

        The observed assignment replaces a session read when the journal has
        one. A command then runs only to name a configuration that no local
        source can name, or to find an agent type that its label lacks.

        For example, a configuration lookup failure preserves the session's
        agent type and configuration ID while leaving the name unavailable.

        Returns
        -------
        AgentDetails or None
            The bounded agent metadata or a safe unavailable marker.
        """
        if self._evidence is not None:
            assigned = await self._evidence.assignment(session_id)
            if _is_usable(assigned):
                return await self._typed(
                    await self._described(assigned), (session_id, basis)
                )
        session = await self._session(session_id, basis)
        if session is None:
            return None
        if not _is_usable(session.agent_config_id):
            return AgentDetails(agent_type=session.agent_type)
        return await self._described(session.agent_config_id, session.agent_type)

    async def _typed(self, details: AgentDetails, key: tuple[str, int]) -> AgentDetails:
        """Ask the session for its agent type when its named label lacks one.

        An unavailable name is asked for again later, so it starts nothing here.

        Returns
        -------
        AgentDetails
            Unchanged if the session now uses a different configuration.
        """
        if details.agent_type or details.configuration_name is None:
            return details
        session = await self._session(*key)
        if session is None or session.agent_config_id != details.configuration_id:
            return details
        return msgspec.structs.replace(details, agent_type=session.agent_type)

    async def _described(
        self, config_id: str, agent_type: str | None = None
    ) -> AgentDetails:
        """Join an assignment to its label, preferring the session's own type.

        Returns
        -------
        AgentDetails
            The name stays None until some source can supply it.
        """
        label = await self._label(config_id)
        name, configured_type = label if label is not None else (None, None)
        return AgentDetails(
            agent_type=agent_type or configured_type,
            configuration_id=config_id,
            configuration_name=name and name[:MAX_CONFIGURATION_NAME_LENGTH],
        )

    async def _label(self, config_id: str) -> ConfigurationLabel | None:
        """Look in memory, then in Studio's cache, then ask Lody once.

        Returns
        -------
        ConfigurationLabel or None
            None while the name is unavailable. A later request tries again.
        """
        known = self._known(config_id)
        if known is not None and known.label is not None:
            note_reuse("agent-config.show")
            return known.label
        # Studio can have read the name since a failure here, so look each time.
        cached = await self._evidence.label(config_id) if self._evidence else None
        if cached is not None:
            note_reuse("agent-config.show")
            return self._keep(config_id, cached, LABEL_CACHE_SECONDS)
        async with self._lock:
            # Another request can have finished this read while this one waited.
            known = self._known(config_id)
            if known is not None:
                return known.label
            return self._keep(config_id, *await self._online_label(config_id))

    async def _online_label(
        self, config_id: str
    ) -> tuple[ConfigurationLabel | None, float]:
        """Start at most one command and say how long to trust its outcome.

        Returns
        -------
        tuple
            The label and its lifetime. A deferred read lasts only until Lody
            could admit it.
        """
        try:
            label = await self._read_configuration(config_id)
        except DeferredError as error:
            wait = error.retry_after
            seconds = FAILURE_CACHE_SECONDS if wait is None else wait
            return None, min(seconds, FAILURE_CACHE_SECONDS)
        except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
            return None, FAILURE_CACHE_SECONDS
        if label is None:
            return None, FAILURE_CACHE_SECONDS
        return label, LABEL_CACHE_SECONDS

    def _known(self, config_id: str) -> _LabelEntry | None:
        """Return an unexpired label or failure.

        Returns
        -------
        _LabelEntry or None
            For example, a recent failure is an entry without a label.
        """
        return fresh_cache_entry(self._labels, config_id, now=_monotonic_time())

    def _keep(
        self, config_id: str, label: ConfigurationLabel | None, seconds: float
    ) -> ConfigurationLabel | None:
        """Remember one outcome and evict the least recently used one.

        Returns
        -------
        ConfigurationLabel or None
            The label that was given.
        """
        remember_cache_entry(
            self._labels,
            config_id,
            _LabelEntry(_monotonic_time() + seconds, label),
            capacity=MAX_CACHE_ENTRIES,
        )
        return label

    async def _session(self, session_id: str, basis: int) -> SessionShowMetadata | None:
        """Ask Lody for a session whose assignment the journal does not hold.

        Returns
        -------
        SessionShowMetadata or None
            Verified metadata or a safe unavailable marker.
        """
        key = (session_id, basis)
        async with self._lock:
            entry = fresh_cache_entry(self._shows, key, now=_monotonic_time())
            if entry is not None:
                return entry.session
            try:
                session = await self._show_reader.read(session_id, basis)
            except OSError, TimeoutError, ProtocolError, msgspec.DecodeError:
                session = None
            seconds = (
                FAILURE_CACHE_SECONDS if session is None else SUCCESS_CACHE_SECONDS
            )
            remember_cache_entry(
                self._shows,
                key,
                _ShowEntry(_monotonic_time() + seconds, session),
                capacity=MAX_CACHE_ENTRIES,
            )
            return session

    async def _read_configuration(self, config_id: str) -> ConfigurationLabel | None:
        """Read a configuration's label after verifying its workspace and ID.

        Returns
        -------
        ConfigurationLabel or None
            The bounded display name or an unavailable marker.
        """
        response = await read_show(
            (
                "agent-config",
                "show",
                config_id,
                "--workspace",
                self._selector,
                "--json",
            ),
            _AgentConfigShowResponse,
            ReadLimits(
                MAX_AGENT_BYTES,
                CONFIG_TIMEOUT_SECONDS,
                allow_transport_logs=True,
            ),
            executable=self._executable,
        )
        if response.ok is not True:
            return None
        if response.workspace_id != self._workspace_id:
            return None
        if response.agent_config.id != config_id:
            return None
        return ConfigurationLabel(
            response.agent_config.name[:MAX_CONFIGURATION_NAME_LENGTH],
            response.agent_config.agent_type,
        )
