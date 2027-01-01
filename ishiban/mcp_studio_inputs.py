"""Validate common closed string fields for Studio MCP tool requests."""

from http import HTTPStatus

from ishiban.mcp_contract import ToolError
from ishiban.studio_roadmap_selection import parse_roadmap_selectors


def required_string(args: dict[str, object], name: str) -> str:
    """Read a nonempty string field from an MCP request.

    Returns
    -------
    str
        The supplied value.

    Raises
    ------
    ToolError
        If the value is missing or is not a nonempty string.
    """
    value = args.get(name)
    if not isinstance(value, str) or not value:
        raise ToolError(HTTPStatus.BAD_REQUEST, f"'{name}' is required.")
    return value


def plan_number(value: str) -> str:
    """Validate one dotted ExecPlan task selector.

    Returns
    -------
    str
        The validated task number.

    Raises
    ------
    ToolError
        If the selector is not a supported dotted task number.
    """
    try:
        plan, _ = parse_roadmap_selectors(value)
    except ValueError as error:
        raise ToolError(HTTPStatus.BAD_REQUEST, str(error)) from error
    if plan is None:
        raise ToolError(HTTPStatus.BAD_REQUEST, "Invalid task number.")
    return plan


def positive_integer(args: dict[str, object], name: str) -> int:
    """Read a positive issue number while excluding booleans.

    Returns
    -------
    int
        The supplied positive number.

    Raises
    ------
    ToolError
        If the value is absent, non-integer or less than one.
    """
    value = args.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(HTTPStatus.BAD_REQUEST, f"'{name}' must be a positive integer.")
    if value < 1:
        raise ToolError(HTTPStatus.BAD_REQUEST, f"'{name}' must be a positive integer.")
    return value
