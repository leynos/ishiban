"""Record which sessions the last complete online list named.

``lody_admission`` stores the keys in the shared budget file after each online
read. ``lody_source`` compares them with Lody's local list, which may be
incomplete. Only short digests are kept, never an ID.
"""

import typing as typ

from ishiban.lody_budget import opaque
from ishiban.lody_feedback import Feedback
from ishiban.protocol import decode_catalogue

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# These keys fill under half of the two-megabyte budget file. Ishiban reads a
# larger list only online.
_MEMBER_LIMIT = 50_000


class _Named(typ.Protocol):
    """Anything with a session ID, in wire or domain form."""

    @property
    def id(self) -> str:
        """Identify the session."""
        ...


def verified_members(
    raw: bytes, outcome: Feedback
) -> tuple[Feedback, list[str] | None]:
    """Restrict freshness evidence to complete, validated catalogues.

    Returns
    -------
    tuple[Feedback, list[str] or None]
        A partial list, for example, earns neither success nor membership.
    """
    page = decode_catalogue(raw)
    if not page.complete:
        return Feedback(), None
    members = member_keys(page.workspace_id, page.sessions)
    return outcome, sorted(members) if len(members) <= _MEMBER_LIMIT else None


def member_keys(workspace_id: str, sessions: cabc.Iterable[_Named]) -> set[str]:
    """Name a workspace and its sessions without storing their IDs.

    Returns
    -------
    set[str]
        For example, 3,000 sessions add about 45 kilobytes to the shared file.
    """
    names = (
        f"workspace:{workspace_id}",
        *(f"session:{session.id}" for session in sessions),
    )
    return {opaque(name)[:12] for name in names}
