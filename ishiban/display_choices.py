"""Shared display choices for independently owned clients.

For example, ``InterfaceState(presentation="list")`` selects a list while
keeping overview density. HTTP cookies and MCP sessions store their own values.
"""

import typing as typ

import msgspec

DENSITIES = frozenset({"overview", "compact", "balanced", "roomy", "comfortable"})
PRESENTATIONS = frozenset({"panorama", "matrix", "list"})
type Density = typ.Literal["overview", "compact", "balanced", "roomy", "comfortable"]
type Presentation = typ.Literal["panorama", "matrix", "list"]


class InterfaceState(msgspec.Struct, forbid_unknown_fields=True, frozen=True):
    """Select immutable display settings for one client.

    Parameters
    ----------
    density : Density, optional
        One of overview (default), compact, balanced, roomy or comfortable.
    presentation : Presentation, optional
        One of panorama (default), matrix or list.

    Raises
    ------
    ValueError
        If either choice is unsupported.

    Examples
    --------
    >>> InterfaceState(density="compact").presentation
    'panorama'
    """

    density: Density = "overview"
    presentation: Presentation = "panorama"

    def __post_init__(self) -> None:
        """Reject invalid direct construction as well as decoded values.

        Raises
        ------
        ValueError
            If either field is outside the declared interface-state enums.
        """
        if self.density not in DENSITIES or self.presentation not in PRESENTATIONS:
            raise ValueError
