"""Decide when to collect default-branch roadmaps, independently of delivery.

For example, a push schedules a check of the authoritative branch head. The
event's commit never becomes the source of a document.
"""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

RECHECK_SECONDS = 900


@dc.dataclass(frozen=True, slots=True)
class Changes:
    """Newest first, with an optional validator for the next conditional read."""

    validator: str | None
    pushes: tuple[str, ...]


class ChangeFeed(typ.Protocol):
    """Supply repository changes, for example since a prior validator."""

    async def changes(self, repository: str, validator: str | None) -> Changes | None:
        """Return changes, or None when no new page is available."""
        ...


type RoadmapPublisher = cabc.Callable[[str], cabc.Awaitable[bool]]


@dc.dataclass(frozen=True, slots=True)
class _Checkpoint:
    """Keep only the newest push and the next unconditional check time."""

    deadline: float
    validator: str | None = None
    push: str | None = None


class RoadmapCollection:
    """Track when each repository was last checked, and what its feed showed.

    The caller must pass only repositories whose access it has just confirmed,
    because this class cannot check access. For example, ``collect_pass``
    passes ``LinkedRepositories.accessible``.
    """

    def __init__(self, feed: ChangeFeed, publisher: RoadmapPublisher) -> None:
        """Bind effect ports without opening a connection or reading a clock."""
        self._feed = feed
        self._publisher = publisher
        self._seen: dict[str, _Checkpoint] = {}

    def retire(self, has_lost: cabc.Callable[[str], bool]) -> int:
        """Forget repositories known to be gone so relinking checks them afresh.

        The caller must confirm the loss. For example, an outage keeps every
        validator, push and deadline for the next successful discovery.

        Returns
        -------
        int
            Number of repositories forgotten.
        """
        kept = {k: v for k, v in self._seen.items() if not has_lost(k)}
        count = len(self._seen) - len(kept)
        self._seen = kept
        return count

    async def check(self, repository: str, now: float) -> bool:
        """Check on admission, after a push and periodically to cover gaps.

        Returns
        -------
        bool
            False when publication failed. A failed push keeps its previous
            validator so the same change can be delivered again.
        """
        prior = self._seen.get(repository)
        if prior is None or now >= prior.deadline:
            return await self._publish(repository, prior or _Checkpoint(now), now)
        page = await self._feed.changes(repository, prior.validator)
        if page is None:
            return True
        latest = page.pushes[0] if page.pushes else prior.push
        read = _Checkpoint(prior.deadline, page.validator, latest)
        if latest != prior.push:
            return await self._publish(repository, read, now)
        self._seen[repository] = read
        return True

    async def _publish(self, repository: str, read: _Checkpoint, now: float) -> bool:
        """Check the branch, and accept ``read`` only if that succeeds.

        Returns
        -------
        bool
            False when publication failed and the checkpoint is unchanged.
        """
        if not await self._publisher(repository):
            return False
        self._seen[repository] = dc.replace(read, deadline=now + RECHECK_SECONDS)
        return True
