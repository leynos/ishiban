"""Validate common closed string fields for Studio MCP tool requests."""

from http import HTTPStatus

from ishiban.mcp_contract import ToolError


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
