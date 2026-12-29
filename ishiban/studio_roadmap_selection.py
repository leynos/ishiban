"""Validate shared Studio roadmap and plan selectors before a read."""

from ishiban.roadmap_plans import TASK_NUMBER
from ishiban.roadmap_resolution import RoadmapRevision, parse_revision


class InvalidTaskNumberError(ValueError):
    """A roadmap plan selector does not match the supported dotted format."""

    def __str__(self) -> str:
        """Return the stable input error shared by the UI and MCP adapters.

        Returns
        -------
        str
            The same validation message for each adapter.
        """
        return "Invalid task number."


def parse_roadmap_selectors(
    plan: str | None,
    revision: str | RoadmapRevision = RoadmapRevision.HEAD,
) -> tuple[str | None, RoadmapRevision]:
    """Validate the optional task and revision selectors used by Studio.

    Returns
    -------
    tuple[str or None, RoadmapRevision]
        ``(None, RoadmapRevision.HEAD)`` selects the default roadmap.

    Raises
    ------
    InvalidTaskNumberError
        A malformed task number.
    """
    if plan is not None and not TASK_NUMBER.fullmatch(plan):
        raise InvalidTaskNumberError
    return plan, parse_revision(revision)
