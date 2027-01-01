"""Decide which pull request a session's tracked upstream branch implies.

Lody's own associations always win. This module supplies one only for a session
without any, and keeps three answers apart: a pull request, a confirmed absence,
and no answer. It performs no I/O.
"""

import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class Upstream(typ.NamedTuple):
    """One branch of one GitHub repository, for example ``leynos/ishiban:fix``."""

    repository: str
    branch: str

    @property
    def label(self) -> str:
        """Name the branch as GitHub does, for display and comparison."""
        return f"{self.repository}:{self.branch}"


class BranchPullRequest(typ.NamedTuple):
    """The facts that order a branch's pull requests and link to the newest."""

    created_at: str
    number: int
    url: str
    status: str


class Inference(typ.NamedTuple):
    """What the evidence says about one session without an explicit association.

    ``upstream`` is None when Git confirmed that the branch tracks nothing.
    ``is_confirmed`` is False while GitHub has not answered for the upstream.
    """

    upstream: Upstream | None
    found: BranchPullRequest | None = None
    is_confirmed: bool = True

    def keeps(self, inferred_from: str) -> bool:
        """Decide whether an earlier inference survives this evidence.

        Returns
        -------
        bool
            True only for the same upstream while GitHub gives no answer.
        """
        if self.is_confirmed or self.upstream is None:
            return False
        return self.upstream.label == inferred_from


def newest(
    candidates: cabc.Iterable[BranchPullRequest],
) -> BranchPullRequest | None:
    """Choose the most recently created pull request.

    GitHub writes creation times in one UTC format, so text order is time order.
    The number and then the URL settle equal times. Comments and updates have no
    effect.

    Returns
    -------
    BranchPullRequest or None
        None without candidates.

    Examples
    --------
    >>> newest([]) is None
    True
    """
    return max(candidates, default=None)
