"""Validate exact raw IDs shared by bounded public session read routes."""

import re

MAX_SESSION_ID_CHARS = 256
_NATIVE_ID = re.compile(r"[A-Za-z0-9_-]+")
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def is_safe_session_id(session_id: str) -> bool:
    """Accept one nonempty bounded ID without normalizing its characters.

    For example, ``".."`` is valid when carried in a query or JSON body.

    Returns
    -------
    bool
        Whether the raw ID fits the observer request contract.
    """
    return (
        bool(session_id)
        and len(session_id) <= MAX_SESSION_ID_CHARS
        and "\0" not in session_id
    )


def public_slug(slug: str | None) -> str | None:
    """Validate the public web selector without exposing a private address.

    Returns
    -------
    str or None
        For example, 'team-one' selects a web route but a URL never does.
    """
    return slug if slug and _SLUG.fullmatch(slug) else None


def is_native_identity(session_id: str, workspace_id: str) -> bool:
    """Validate both exact components of a native session identity.

    Returns
    -------
    bool
        For example, letters, digits, underscores and hyphens are valid.
        A slash in either component makes the identity ambiguous.
    """
    return bool(_NATIVE_ID.fullmatch(session_id) and _NATIVE_ID.fullmatch(workspace_id))
