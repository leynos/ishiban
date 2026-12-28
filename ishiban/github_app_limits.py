"""Recognize a GraphQL rate limit that GitHub reports with HTTP 200."""

import json
import typing as typ

from ishiban.github_app_config import GitHubRateLimitError

if typ.TYPE_CHECKING:
    import datetime as dt

    from ishiban.github_app_http import GitHubGraphQLResponse

_LIMIT_TYPES = frozenset({"RATE_LIMITED", "RATE_LIMIT"})


def _is_refused(payload: object) -> bool:
    """Look for a rate-limit error in a decoded GraphQL response.

    Returns
    -------
    bool
        For example, ``False`` when only another error type is present.
    """
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if not isinstance(errors, list):
        return False
    found = {str(item.get("type")) for item in errors if isinstance(item, dict)}
    return not _LIMIT_TYPES.isdisjoint(found)


def raise_for_graphql_limit(response: GitHubGraphQLResponse, now: dt.datetime) -> None:
    """Reject a refused query, for example ``{"errors": [{"type": "RATE_LIMITED"}]}``.

    A complete answer that spent the last point is still an answer, so an empty
    quota alone does not raise.

    Raises
    ------
    GitHubRateLimitError
        With the seconds until GitHub resets the quota, when it says.
    """
    if not _is_refused(json.loads(response.body)):
        return
    reset = response.rate_limit.reset_at or ""
    delay = int(reset) - int(now.timestamp()) if reset.isdecimal() else None
    message = "GitHub GraphQL rate limit exceeded."
    raise GitHubRateLimitError(message, retry_after_seconds=delay)
