"""Translate the bounded Lody CLI into Ishiban's read-only source ports.

``LodySource.ports()`` supplies one implementation for both roles in
``SourcePorts``. Each attachment reads ``lody_observer.observer_lines``,
recognizes diagnostics with ``observer_diagnostics.observer_error_summary``
and validates events with ``protocol.decode_event``. Sequence tracking stays
local to the attachment. This adapter pairs each validated event with its
original bytes so the journal can preserve provenance.
"""

import contextlib
import dataclasses as dc
import typing as typ

import msgspec

from ishiban import observation
from ishiban.lody import read_catalogue
from ishiban.lody_observer import observer_lines
from ishiban.observer_diagnostics import observer_error_summary
from ishiban.protocol import MAX_LINE_BYTES, StreamPosition, decode_event

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.observation import CataloguePage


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
            yield observation.SourceDiagnostic(summary)
            continue
        event = decode_event(line, workspace_id, position)
        yield observation.Observation(
            msgspec.convert(
                event, type=observation.LifecycleEvent, from_attributes=True
            ),
            line,
        )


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
        """
        return await self._read(offline=False)

    async def discover_offline(self) -> CataloguePage:
        """Read only Lody's local cache without syncing over Streams.

        Returns
        -------
        CataloguePage
            Successful, validated local-cache catalogue metadata.
        """
        return await self._read(offline=True)

    async def _read(self, *, offline: bool) -> CataloguePage:
        """Decode and validate one online or offline catalogue response.

        Returns
        -------
        CataloguePage
            Successful, validated catalogue metadata.

        Raises
        ------
        observation.ProtocolError
            If decoding fails or the response is unsuccessful or unnamed.
        """
        try:
            page = (
                await read_catalogue(self.workspace, self.executable, offline=True)
                if offline
                else await read_catalogue(self.workspace, self.executable)
            )
        except msgspec.DecodeError as error:
            message = "Catalogue response is malformed."
            raise observation.ProtocolError(message) from error
        page.require_success()
        return page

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
        return observation.SourcePorts(self, self.observe)
