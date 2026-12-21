"""Format native links shared by the session and dashboard serializers."""

from ishiban.session_identity import is_native_identity

_NATIVE_LINK_LIMIT = 8192


def native_lody_url(session_id: str, workspace_id: str) -> str | None:
    """Apply Lody's session-link parser contract to board and export routes.

    Returns
    -------
    str or None
        For example, a slash would require forbidden percent encoding.
    """
    if not is_native_identity(session_id, workspace_id):
        return None
    url = f"lody://session/{session_id}?workspace={workspace_id}"
    return url if len(url) <= _NATIVE_LINK_LIMIT else None


def is_native_linkable(session_id: str, workspace_id: str) -> bool:
    """Check whether the native adapter can encode this exact identity.

    Returns
    -------
    bool
        For example, an overlong link cannot be opened by the client.
    """
    return native_lody_url(session_id, workspace_id) is not None
