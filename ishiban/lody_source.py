"""Translate the bounded Lody CLI into Ishiban's read-only source ports.

``LodySource.ports()`` supplies one implementation for every role in
``SourcePorts``. Each attachment reads ``lody_observer.observer_lines``,
recognizes diagnostics with ``observer_diagnostics.observer_error_summary``
and validates events with ``protocol.decode_event``. Sequence tracking stays
local to the attachment. This adapter pairs each validated event with its
original bytes so the journal can preserve provenance.
"""

import contextlib
import dataclasses as dc
import re
import typing as typ

import msgspec

from ishiban import observation
from ishiban.lody import read_catalogue
from ishiban.lody_admission import ACTIVE, observe_feedback
from ishiban.lody_membership import member_keys
from ishiban.lody_observer import ROOM_LINE, observer_lines
from ishiban.lody_usage import note_reuse
from ishiban.observer_diagnostics import observer_error_summary
from ishiban.protocol import MAX_LINE_BYTES, StreamPosition, decode_event

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.observation import CataloguePage

# ``observer_error_summary`` cuts the headline at its first parenthesis, so only
# its own allowlisted suffix can match here.
_RATE_LIMITED = re.compile(
    r" \((?:HTTP 429(?:, [a-z_]+)?|(?:HTTP \d{3}, )?rate_limited)\)\Z"
)


def _diagnostic(summary: str) -> observation.SourceDiagnostic:
    """Mark a sanitized Lody headline that reports a rate limit.

    Returns
    -------
    observation.SourceDiagnostic
        For example, an ``HTTP 429`` suffix sets ``is_rate_limited``.
    """
    return observation.SourceDiagnostic(
        summary, is_rate_limited=_RATE_LIMITED.search(summary) is not None
    )


async def _translated(
    lines: cabc.AsyncIterator[bytes], workspace_id: str
) -> cabc.AsyncGenerator[observation.Observation | observation.SourceDiagnostic]:
    """Keep validation and sequence tracking local to this attachment.

    Yields
    ------
    observation.Observation or observation.SourceDiagnostic
        Original bytes accompany validated events only. For example, a
        refusal headline does not consume a stream position.
    """
    position = StreamPosition()
    async for line in lines:
        summary = observer_error_summary(line)
        if summary is not None:
            if line != ROOM_LINE:
                with contextlib.suppress(observation.ProtocolError):
                    await observe_feedback(line)
            yield _diagnostic(summary)
            continue
        event = decode_event(line, workspace_id, position)
        yield observation.Observation(
            msgspec.convert(
                event, type=observation.LifecycleEvent, from_attributes=True
            ),
            line,
        )


async def _validated(read: cabc.Awaitable[CataloguePage]) -> CataloguePage:
    """Require a decoded, successful page from one Lody catalogue read.

    Returns
    -------
    CataloguePage
        The page, for example one without any sessions.

    Raises
    ------
    observation.ProtocolError
        If decoding fails or the response is unsuccessful or unnamed.
    """
    try:
        page = await read
    except msgspec.DecodeError as error:
        message = "Catalogue response is malformed."
        raise observation.ProtocolError(message) from error
    page.require_success()
    return page


@dc.dataclass(frozen=True, slots=True)
class LodySource:
    """Bind the selector and executable before invoking collector use cases."""

    workspace: str
    executable: str = "lody"

    async def discover(self) -> CataloguePage:
        """Read one bounded catalogue, for example an empty complete workspace.

        Returns
        -------
        CataloguePage
            Successful, validated catalogue metadata.

        Raises
        ------
        observation.ProtocolError
            When the local list lacks a session that Lody last confirmed.
        """
        admission = ACTIVE.get()
        if admission is not None:
            cache = await admission.apply(
                lambda state: (state.fresh.get("session.list", 0), state.members)
            )
            if cache[0] > admission.clock():
                page = await self.discover_offline()
                local = member_keys(page.workspace_id, page.sessions)
                # Its facts are as new as the last online read, or newer. Only a
                # lost session suggests that the local list is incomplete.
                if cache[1] is None or not local.issuperset(cache[1]):
                    message = "Offline catalogue lacks verified sessions."
                    raise observation.ProtocolError(message)
                note_reuse("session.list")
                return dc.replace(page, is_cached=True)
        return await _validated(read_catalogue(self.workspace, self.executable))

    async def discover_offline(self) -> CataloguePage:
        """Read only Lody's local cache, for example while Lody refuses reads.

        Returns
        -------
        CataloguePage
            Successful, validated catalogue metadata from the cache.
        """
        if admission := ACTIVE.get():
            await admission.offline_slot()
        return await _validated(
            read_catalogue(self.workspace, self.executable, offline=True)
        )

    @contextlib.asynccontextmanager
    async def observe(
        self, workspace_id: str
    ) -> cabc.AsyncIterator[
        cabc.AsyncIterator[observation.Observation | observation.SourceDiagnostic]
    ]:
        """Own the child and its pump until cancellation or stream exit.

        Yields
        ------
        AsyncIterator
            A stream validated against the canonical workspace ID.
        """
        async with (
            observer_lines(
                self.workspace,
                executable=self.executable,
                max_line_bytes=MAX_LINE_BYTES,
            ) as lines,
            contextlib.aclosing(_translated(lines, workspace_id)) as records,
        ):
            yield records

    def ports(self) -> observation.SourcePorts:
        """Expose both capabilities, for example to the CLI composition root.

        Returns
        -------
        observation.SourcePorts
            The catalogue and stream share one configured selector.
        """
        return observation.SourcePorts(self, self.observe, self.discover_offline)
