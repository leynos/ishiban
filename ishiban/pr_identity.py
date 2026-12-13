"""Canonical GitHub pull-request URL identity.

For example, ``pr_repository(url)`` returns the lowercase ``owner/repo`` key
used by the default-branch cache and stack-facts translation.
"""

import re

PR_URL = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)/?\Z"
)


def pr_repository(url: str) -> str | None:
    """Return normalized ``owner/repo`` for one validated GitHub PR URL.

    Returns
    -------
    str or None
        Lowercase ``owner/repo`` when the URL matches a GitHub pull request.

    Examples
    --------
    >>> pr_repository("https://github.com/Leynos/Ishiban/pull/42")
    'leynos/ishiban'
    """
    match = PR_URL.fullmatch(url)
    if match is None:
        return None
    owner, repository, _number = match.groups()
    return f"{owner}/{repository}".lower()
