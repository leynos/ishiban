"""Recognize GitHub rate limits in bounded error envelopes.

The App HTTP and batch adapters use ``has_rate_limit_error`` to identify
explicit refusals and ``pr_quota_refused`` to stop PR requests on quota
exhaustion. Both classify decoded input without I/O. The Studio GitHub and
ExecPlan readers call ``raise_for_graphql_limit``, which raises the App
configuration module's ``GitHubRateLimitError`` with the available reset delay.
"""

import json
import typing as typ

from ishiban.github_app_config import GitHubRateLimitError

if typ.TYPE_CHECKING:
    import datetime as dt

    from ishiban.github_app_http import GitHubGraphQLResponse

_LIMIT_TYPES = frozenset({"RATE_LIMITED", "RATE_LIMIT"})


def _reports_limit(error: object) -> bool:
    """Classify one error locally without retaining its message.

    Returns
    -------
    bool
        True for an explicit type or GitHub's secondary-limit wording.
    """
    if not isinstance(error, dict):
        return False
    if str(error.get("type")) in _LIMIT_TYPES:
        return True
    message = error.get("message")
    return isinstance(message, str) and "secondary rate limit" in message.casefold()


def has_rate_limit_error(payload: object) -> bool:
    """Inspect a bounded HTTP or GraphQL error envelope.

    Returns
    -------
    bool
        For example, a PR title containing "secondary rate limit" is ignored.
    """
    if _reports_limit(payload):
        return True
    errors = payload.get("errors") if isinstance(payload, dict) else None
    return isinstance(errors, list) and any(map(_reports_limit, errors))


def pr_quota_refused(
    payload: object, *, has_errors: bool, remaining: int | None
) -> bool:
    """Classify a PR response that has errors or no data.

    Returns
    -------
    bool
        For example, zero points plus errors signals primary exhaustion.
    """
    if has_errors and remaining == 0:
        return True
    return has_rate_limit_error(payload)


def raise_for_graphql_limit(response: GitHubGraphQLResponse, now: dt.datetime) -> None:
    """Reject a refused query, for example ``{"errors": [{"type": "RATE_LIMITED"}]}``.

    A complete answer that spent the last point is still an answer, so an empty
    quota alone does not raise.

    Raises
    ------
    GitHubRateLimitError
        With the seconds until GitHub resets the quota, when it says.
    """
    if not has_rate_limit_error(json.loads(response.body)):
        return
    reset = response.rate_limit.reset_at or ""
    delay = int(reset) - int(now.timestamp()) if reset.isdecimal() else None
    message = "GitHub GraphQL rate limit exceeded."
    raise GitHubRateLimitError(message, retry_after_seconds=delay)
