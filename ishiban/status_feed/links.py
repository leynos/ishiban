"""Resolve canonical Lody destinations for exported sessions.

This mirrors ``src/ui/lody-link.ts`` and the root resolution in
``src/session-families.ts`` so a feed link opens the same thread as the
board's **Open in Lody** control. Keep the three in step.
"""

import re
import typing as typ
from urllib import parse

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# URL parsers normalize dot-segment paths, even when IDs are percent-encoded.
_NORMALIZED_PATH_SEGMENTS = frozenset({".", ".."})
_WEB_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")


def resolve_root_id(session_id: str, parents: cabc.Mapping[str, str | None]) -> str:
    """Follow parent links to the family root, tolerating gaps and cycles.

    ``parents`` maps every retained session to its optional parent. A parent
    that is not retained ends the walk at the last retained session; a cycle
    resolves to its smallest identifier.

    Returns
    -------
    str
        The identifier whose thread carries the session as a tab.

    Examples
    --------
    >>> resolve_root_id("child", {"root": None, "child": "root"})
    'root'
    >>> resolve_root_id("a", {"a": "b", "b": "a"})
    'a'
    """
    path: list[str] = []
    current = session_id
    while current not in path:
        path.append(current)
        parent = parents.get(current)
        if parent is None or parent not in parents:
            return current
        current = parent
    return min(path[path.index(current) :])


def session_link(
    session_id: str, root_id: str, workspace_id: str, workspace_slug: str
) -> str | None:
    """Return the web or native Lody link for one session, if one is safe.

    Returns
    -------
    str or None
        The canonical destination, or ``None`` when the identifier would be
        rewritten by URL normalization.

    Examples
    --------
    >>> session_link("child", "root", "w1", "leynos")
    'https://lody.ai/leynos/sessions/root?tab=session%3Achild'
    >>> session_link("s1", "s1", "w1", "w1")
    'lody://session/s1?workspace=w1'
    """
    has_web_route = (
        workspace_slug != workspace_id and _WEB_SLUG.match(workspace_slug) is not None
    )
    if has_web_route:
        if root_id in _NORMALIZED_PATH_SEGMENTS:
            return None
        tab = (
            ""
            if session_id == root_id
            else "?" + parse.urlencode({"tab": f"session:{session_id}"})
        )
        return (
            f"https://lody.ai/{parse.quote(workspace_slug, safe='')}"
            f"/sessions/{parse.quote(root_id, safe='')}{tab}"
        )
    if session_id in _NORMALIZED_PATH_SEGMENTS:
        return None
    return (
        f"lody://session/{parse.quote(session_id, safe='')}"
        f"?workspace={parse.quote(workspace_id, safe='')}"
    )
