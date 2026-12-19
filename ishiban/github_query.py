"""Build bounded GraphQL selections for validated GitHub pull-request URLs.

For example, ``batch_fields(urls, known_defaults)`` emits one repository alias
per PR and selects ``defaultBranchRef`` at most once per unknown repository.
"""

import typing as typ

from ishiban.github_reviews import CODERABBIT_REVIEW_AUTHOR, MAX_PR_REVIEWS
from ishiban.pr_identity import PR_URL, pr_repository
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def _is_known_default_branch(
    repo: str | None,
    known_defaults: cabc.Mapping[str, str] | None,
) -> bool:
    """Report whether one repository already has a known default branch.

    Returns
    -------
    bool
        ``True`` when ``repo`` has a known default branch.
    """
    if repo is None or known_defaults is None:
        return False
    return bool(known_defaults.get(repo))


def batch_fields(
    urls: list[str],
    *,
    known_defaults: cabc.Mapping[str, str] | None = None,
) -> list[str]:
    """Select ``defaultBranchRef`` at most once per unknown repository.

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
        include_default = needs_default and not _is_known_default_branch(
            repo, known_defaults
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
        "baseRefName headRefName isCrossRepository mergedAt headRefOid "
        f'reviews(last:{MAX_PR_REVIEWS},author:"{CODERABBIT_REVIEW_AUTHOR}")'
        "{nodes{author{login} commit{oid} state}}}}"
    )
