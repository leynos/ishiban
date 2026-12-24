"""Validate GitHub answers and classify failures for the Studio sync."""

import json

from ishiban.github_app_config import GitHubAppError, GitHubRateLimitError
from ishiban.protocol import ProtocolError


def failure_category(error: BaseException) -> tuple[str, int | None]:
    """Extract fixed ADR 0011 category and optional retry delay from an error.

    Returns
    -------
    tuple[str, int | None]
        Diagnostic category and optional retry delay in seconds.
    """
    match error:
        case GitHubRateLimitError():
            return error.category, error.retry_after_seconds
        case GitHubAppError():
            return error.category, None
        case TimeoutError():
            return "deadline", None
        case _:
            return "protocol", None


def is_identified_issue(node: object) -> bool:
    """Check identity before replacing previously usable data.

    Returns
    -------
    bool
        Whether a positive issue number is present.
    """
    if not isinstance(node, dict):
        return False
    number = node.get("number")
    return type(number) is int and number > 0


def repository_field(body: bytes, field: str) -> dict[str, object]:
    """Reject partial GraphQL errors, including HTTP 200 errors.

    Returns
    -------
    dict[str,object]
        Requested repository field.

    Raises
    ------
    ProtocolError
        On a missing or invalid object.
    """
    payload = json.loads(body)
    if isinstance(payload, dict) and not payload.get("errors"):
        for key in ("data", "repository", field):
            payload = payload.get(key)
            if not isinstance(payload, dict):
                break
        else:
            return payload
    message = "Malformed GitHub response."
    raise ProtocolError(message)
