"""Reserve session identities and translate fresh observations for projection.

JournalWriter owns the transaction. The session_registry reserves public
identities, while this module validates upstream references and translates
them without losing the original evidence.
"""

import typing as typ

import msgspec

from ishiban.session_registry import ExternalSessionRef
from ishiban.source_policy import owns_collector
from ishiban.storage.journal_writer import ValidatedEnvelope
from ishiban.storage.session_registry import bind_legacy, bind_session

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.domain import Envelope
    from ishiban.session_registry import SessionIdFactory


async def reserve_and_translate_observation(
    connection: AsyncConnection,
    workspace_id: str,
    incoming: ValidatedEnvelope,
    new_session_id: SessionIdFactory,
) -> ValidatedEnvelope:
    """Reserve the public session ID and translate it within the journal write.

    For example, two sources observing external session '1' receive separate
    public IDs while the original event remains available in the journal.

    Returns
    -------
    ValidatedEnvelope
        Projection input paired with the upstream payload.

    Raises
    ------
    ValueError
        If the version is unsupported or the session identities disagree.
    """
    event = incoming.envelope
    provider = incoming.provider_instance
    if event.version != 1:
        raise ValueError
    if owns_collector(provider):
        await bind_legacy(connection, event.workspace_id, event)
        return incoming
    if event.type in {"ready", "error"}:
        return incoming
    return await _bind_observed_session(
        connection, workspace_id, incoming, new_session_id
    )


async def _bind_observed_session(
    connection: AsyncConnection,
    workspace_id: str,
    incoming: ValidatedEnvelope,
    new_session_id: SessionIdFactory,
) -> ValidatedEnvelope:
    """Translate session references while retaining upstream evidence.

    For example, a remote turn keeps its raw payload and gains a public ID.

    Returns
    -------
    ValidatedEnvelope
        A projection input scoped to the local workspace.

    Raises
    ------
    ValueError
        If the session identity is missing or inconsistent.
    """
    event = incoming.envelope
    provider = incoming.provider_instance
    session = event.session
    external_id = session.session_id if session else event.session_id
    if not external_id or event.session_id not in {None, external_id}:
        message = "Observation session identities must be present and agree."
        raise ValueError(message)
    ref = ExternalSessionRef(provider, event.workspace_id, external_id)
    public_id = await bind_session(
        connection, workspace_id, ref, new_session_id=new_session_id
    )
    # Injected adapters may have only a typed envelope. Encode the upstream
    # version before translating either identity in the projection.
    raw = (
        incoming.raw_payload
        if incoming.raw_payload is not None
        else msgspec.json.encode(event)
    )
    return ValidatedEnvelope(
        _translate(event, workspace_id, public_id), raw, provider_instance=provider
    )


def _translate(event: Envelope, workspace_id: str, public_id: str) -> Envelope:
    """Translate both session references without mutating upstream evidence.

    Returns
    -------
    Envelope
        For example, the outer ID and an embedded session receive the same UUID.
    """
    session = event.session
    return msgspec.structs.replace(
        event,
        workspace_id=workspace_id,
        session_id=public_id,
        session=msgspec.structs.replace(session, session_id=public_id)
        if session
        else None,
    )
