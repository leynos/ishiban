"""Keep an unavailable upstream distinct from a confirmed loss of access."""

from hypothesis import given
from hypothesis import strategies as st

from ishiban.repository_access import (
    AccessEvidence,
    Discovery,
    LinkedRepositories,
    RepositoryStatus,
    classify_repositories,
)

_NAMES = st.sampled_from(["a/one", "a/two", "b/one", "b/two"])
_STATUSES = st.dictionaries(_NAMES, st.sampled_from(RepositoryStatus))
_EVIDENCE = st.builds(
    AccessEvidence,
    is_membership_current=st.booleans(),
    is_access_current=st.booleans(),
    unverified_owners=st.frozensets(st.sampled_from(["a", "b"])),
)


@given(_STATUSES, _EVIDENCE, _NAMES)
def test_only_current_evidence_admits_or_retires(
    statuses: dict[str, RepositoryStatus], evidence: AccessEvidence, name: str
) -> None:
    """Every linked name has one meaning, and doubt never discards a checkpoint."""
    linked = classify_repositories(statuses, evidence)
    groups = (linked.accessible, linked.denied, linked.unresolved)
    assert frozenset().union(*groups) == frozenset(statuses), "Classify every name."
    assert sum(map(len, groups)) == len(statuses), "Never classify a name twice."
    if not evidence.covers(name):
        assert name not in linked.accessible, "Skip access nobody has verified."
        assert name not in linked.denied, "An outage is not a refusal."
    if name not in statuses:
        assert linked.has_lost(name) == evidence.is_membership_current, (
            "Only a successful membership read proves that a name was unlinked."
        )
    if name in linked.unresolved:
        assert not linked.has_lost(name), "Keep an unresolved checkpoint."


def _evidence(*, is_current: bool) -> AccessEvidence:
    """Report both upstreams as current, or both as unavailable.

    Returns
    -------
    AccessEvidence
        Evidence with no partially failed installation.
    """
    return AccessEvidence(
        is_membership_current=is_current, is_access_current=is_current
    )


def test_an_authoritative_empty_workspace_is_not_an_outage() -> None:
    """A confirmed empty set retires checkpoints that an outage would keep."""
    empty = classify_repositories({}, _evidence(is_current=True))
    assert empty == LinkedRepositories(), "Report a complete, empty discovery."
    assert empty.has_lost("a/one"), "The repository was unlinked."
    outage = classify_repositories({}, _evidence(is_current=False))
    assert outage.discovery is Discovery.UNAVAILABLE, "Nothing was confirmed."
    assert not outage.has_lost("a/one"), "Keep the checkpoint until discovery works."


def test_partial_inventory_keeps_only_verified_decisions() -> None:
    """An outage for owner b must not hide a confirmed refusal for owner a."""
    evidence = AccessEvidence(
        is_membership_current=True,
        is_access_current=True,
        unverified_owners=frozenset({"b"}),
    )
    result = classify_repositories(
        {
            "a/one": RepositoryStatus.ACCESSIBLE,
            "a/two": RepositoryStatus.SUSPENDED,
            "b/one": RepositoryStatus.NOT_INSTALLED,
        },
        evidence,
    )
    assert result.discovery is Discovery.DEGRADED, "Report partial coverage."
    assert result.accessible == {"a/one"}, "Admit verified access."
    assert result.denied == {"a/two"}, "Only a confirmed refusal retires a row."
    assert result.unresolved == {"b/one"}, "Keep the unknown owner's checkpoint."
