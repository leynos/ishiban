"""Separate confirmed repository access from what an outage leaves unknown.

Lody supplies a workspace's linked repositories and GitHub supplies access to
each one. Either can fail alone, so a missing name is not proof that a
repository was unlinked. For example, a failed Lody read retains membership
while GitHub can still confirm access to the cached names.
"""

import dataclasses as dc
import enum
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class RepositoryStatus(enum.StrEnum):
    """Represent one access status from the repository inventory."""

    ACCESSIBLE = "accessible"
    NOT_INSTALLED = "not_installed"
    SUSPENDED = "suspended"
    UNKNOWN = "unknown"


class Discovery(enum.StrEnum):
    """Describe how much of one discovery pass can be relied upon."""

    AUTHORITATIVE = "authoritative"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


@dc.dataclass(frozen=True, slots=True)
class AccessEvidence:
    """State which upstream reads currently support the cached rows."""

    is_membership_current: bool
    is_access_current: bool
    unverified_owners: frozenset[str] = frozenset()

    def covers(self, repository: str) -> bool:
        """Check whether GitHub currently vouches for one repository's status.

        Returns
        -------
        bool
            For example, a failed installation leaves its owner uncovered.
        """
        owner = repository.partition("/")[0]
        return self.is_access_current and owner not in self.unverified_owners


@dc.dataclass(frozen=True, slots=True)
class LinkedRepositories:
    """Hold confirmed access, confirmed refusals and unresolved names apart."""

    accessible: frozenset[str] = frozenset()
    denied: frozenset[str] = frozenset()
    unresolved: frozenset[str] = frozenset()
    discovery: Discovery = Discovery.AUTHORITATIVE
    is_membership_current: bool = True

    def has_lost(self, repository: str) -> bool:
        """Require positive evidence before treating a repository as gone.

        Returns
        -------
        bool
            For example, an unlinked repository is lost after a successful
            Lody read, but never because that read failed.
        """
        if repository in self.denied:
            return True
        known = self.accessible | self.unresolved
        return self.is_membership_current and repository not in known


def classify_repositories(
    statuses: cabc.Mapping[str, RepositoryStatus], evidence: AccessEvidence
) -> LinkedRepositories:
    """Interpret cached access statuses in the light of the latest reads.

    Returns
    -------
    LinkedRepositories
        For example, ``not_installed`` is a refusal only while GitHub's
        inventory is current.
    """
    covered = {name for name in statuses if evidence.covers(name)}
    accessible = frozenset(
        n for n in covered if statuses[n] is RepositoryStatus.ACCESSIBLE
    )
    unresolved = frozenset(statuses) - covered
    unresolved |= {
        name for name in covered if statuses[name] is RepositoryStatus.UNKNOWN
    }
    is_complete = (
        evidence.is_membership_current
        and evidence.is_access_current
        and not evidence.unverified_owners
    )
    discovery = Discovery.AUTHORITATIVE if is_complete else Discovery.DEGRADED
    if not is_complete and not accessible:
        discovery = Discovery.UNAVAILABLE
    return LinkedRepositories(
        accessible=accessible,
        denied=frozenset(covered) - accessible - unresolved,
        unresolved=unresolved,
        discovery=discovery,
        is_membership_current=evidence.is_membership_current,
    )
