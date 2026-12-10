"""Build bounded GraphQL selections for validated GitHub pull-request URLs.

For example, ``batch_fields(urls, cache)`` emits one repository alias per PR
and selects ``defaultBranchRef`` at most once per uncached repository.
"""

import typing as typ

from ishiban.pr_identity import PR_URL, pr_repository
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    from ishiban.default_branch_cache import DefaultBranchCache


def _is_cached_default_branch(
    repo: str | None,
    default_branches: DefaultBranchCache | None,
    known_defaults: dict[str, str] | None = None,
) -> bool:
    """Report whether one repository already has a fresh known default branch.

    Returns
    -------
    bool
        ``True`` when ``repo`` has a known or live cached default branch.
    """
    if repo is None:
        return False
    if known_defaults is not None and known_defaults.get(repo):
        return True
    if default_branches is None:
        return False
    return default_branches.get(repo) is not None


def batch_fields(
    urls: list[str],
    default_branches: DefaultBranchCache | None,
    *,
    known_defaults: dict[str, str] | None = None,
) -> list[str]:
    """Select ``defaultBranchRef`` at most once per uncached repository.

    Returns
    -------
    list[str]
        GraphQL field selections for each validated PR in the batch.
    """
    requested_defaults: set[str] = set()
    fields: list[str] = []
    for index, url in enumerate(urls):
        repo = pr_repository(url)
        needs_default = repo is not None and repo not in requested_defaults
        include_default = needs_default and not _is_cached_default_branch(
            repo, default_branches, known_defaults
        )
        if include_default and repo is not None:
            requested_defaults.add(repo)
        fields.append(pr_field(index, url, include_default_branch=include_default))
    return fields


def pr_field(index: int, url: str, *, include_default_branch: bool = True) -> str:
    """Build a GraphQL selection only from a validated repository URL.

    Returns
    -------
    str
        A GraphQL repository selection with one PR and optional default branch.

    Raises
    ------
    ProtocolError
        If the URL is not an allowed GitHub pull request.
    """
    match = PR_URL.fullmatch(url)
    if match is None:
        message = "Invalid GitHub PR URL."
        raise ProtocolError(message)
    owner, repository, number = match.groups()
    default_selection = "defaultBranchRef{name} " if include_default_branch else ""
    return (
        f'p{index}:repository(owner:"{owner}",name:"{repository}")'
        f"{{{default_selection}pullRequest(number:{number}){{title state isDraft "
        "baseRefName headRefName isCrossRepository mergedAt}}"
    )
