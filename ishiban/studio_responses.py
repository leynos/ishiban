"""Describe what each Studio read found, without choosing an HTTP status.

For example, ``missing_issue_response`` reports ``absent`` when the provider
answered and ``unavailable`` when it did not. ``studio_api`` maps both.
"""

import dataclasses as dc
import typing as typ

from ishiban.repository_access import AccessEvidence, RepositoryStatus
from ishiban.studio_github_responses import missing_issue_outcome
from ishiban.studio_lody import SyncOutcome
from ishiban.studio_lody_sync import PARTIAL_ACCESS

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.github_facts import IssueRecord
    from ishiban.storage.remote_cache import SyncWatermark
    from ishiban.studio_catalogue_refresh import RefreshProgress

type StudioResult = typ.Literal["found", "absent", "unavailable"]

_FRESH_STATUSES = frozenset({"ok", "not_modified"})


def cached_outcome(
    wm: SyncWatermark | None, now: str, *, force: bool
) -> SyncOutcome | None:
    """Return a cached or backed-off outcome, or None when a refresh is due.

    Returns
    -------
    SyncOutcome or None
        Reusable outcome respecting provider backoff even when forced.
    """
    if wm is None:
        return None
    if wm.retry_after_at and now < wm.retry_after_at:
        is_partial = wm.last_status == PARTIAL_ACCESS
        return SyncOutcome(
            freshness="stale",
            error_category=PARTIAL_ACCESS if is_partial else wm.last_error_category,
            synced_at=wm.fetched_at,
        )
    if force or wm.last_status not in _FRESH_STATUSES:
        return None
    if now < wm.expires_at:
        return SyncOutcome(freshness="cached", synced_at=wm.fetched_at)
    return None


def access_evidence(links: SyncOutcome, access: SyncOutcome) -> AccessEvidence:
    """State which cached links and access statuses the latest reads support.

    A partial GitHub result supports every owner except those it names. Served
    again during provider backoff, it names none, so it supports no owner.

    Returns
    -------
    AccessEvidence
        For example, a failed Lody read leaves membership unconfirmed.
    """
    return inventory_evidence(
        links.error_category, access.error_category, access.unverified_owners
    )


def inventory_evidence(
    link_error: str | None, access_error: str | None, unverified: frozenset[str]
) -> AccessEvidence:
    """Translate provider outcomes without requiring a synchronization record.

    Returns
    -------
    AccessEvidence
        A partial listing without named exceptions covers no owner.
    """
    is_partial = access_error == PARTIAL_ACCESS
    return AccessEvidence(
        is_membership_current=link_error is None,
        is_access_current=access_error is None or (is_partial and bool(unverified)),
        unverified_owners=unverified,
    )


@dc.dataclass(frozen=True, slots=True)
class StudioResponse:
    """Read-only Studio JSON payload paired with what the read found.

    ``absent`` means that the resource is unknown. ``unavailable`` means that a
    failed read left nothing to show.
    """

    payload: dict[str, object]
    result: StudioResult = "found"


def pick_freshness(
    outcomes: tuple[SyncOutcome | None, ...],
) -> tuple[str, str | None]:
    """Combine sync outcomes into one freshness label and optional error code.

    Returns
    -------
    tuple[str, str | None]
        Freshness label and first redacted error category when degraded.
    """
    first_freshness = "cached"
    for item in outcomes:
        if item is None:
            continue
        if item.error_category is not None:
            return "stale", item.error_category
        if first_freshness == "cached" and item.freshness != "cached":
            first_freshness = item.freshness
    return first_freshness, None


def missing_issue_response(
    outcome: SyncOutcome | None, link_failures: tuple[SyncOutcome, ...] = ()
) -> StudioResponse:
    """Tell a failed cold issue lookup from an issue that does not exist.

    Only the lookup decides that. ``link_failures`` qualify the freshness, for
    example when Lody could not list repositories but GitHub answered.

    Returns
    -------
    StudioResponse
        Empty issue payload marked unavailable or absent.
    """
    outcome = missing_issue_outcome(outcome)
    freshness, category = pick_freshness((outcome, *link_failures))
    return StudioResponse(
        {"freshness": freshness, "errorCategory": category, "issue": None},
        result="absent" if outcome.is_confirmed_absent else "unavailable",
    )


def studio_response(
    fields: dict[str, object],
    outcomes: tuple[SyncOutcome | None, ...],
    *,
    is_empty: bool,
) -> StudioResponse:
    """Build one :class:`StudioResponse` with its freshness.

    Returns
    -------
    StudioResponse
        JSON payload, unavailable only when a failed read left it empty.
    """
    freshness, category = pick_freshness(outcomes)
    return StudioResponse(
        payload={
            "freshness": freshness,
            "errorCategory": category,
            "syncedAt": min(
                (item.synced_at for item in outcomes if item and item.synced_at),
                default=None,
            ),
            **fields,
        },
        result="unavailable" if is_empty and category is not None else "found",
    )


def catalogue_response(
    fields: dict[str, object],
    outcome: SyncOutcome,
    progress: RefreshProgress | None,
) -> StudioResponse:
    """Report dispatch choices with the state of any unfinished refresh.

    A deferred read has not failed, so an empty cache stays ``found`` while its
    first refresh waits. A null ``syncedAt`` then says that nothing is verified.

    Returns
    -------
    StudioResponse
        ``refresh`` is null unless a later request can complete the snapshot.
    """
    is_empty = not any(value for key, value in fields.items() if key != "workspaceId")
    if progress is not None and is_empty:
        outcome = dc.replace(outcome, synced_at=None)
    refresh = None if progress is None else progress.payload()
    return studio_response(
        {"refresh": refresh, **fields},
        (outcome,),
        is_empty=is_empty and progress is None,
    )


@dc.dataclass(frozen=True, slots=True)
class ReadableRepositories:
    """Repositories that Studio may read, and how well it knows them.

    Lody supplies the links and GitHub supplies the access. For example, a
    repository missing from ``names`` is absent only if Lody answered.
    """

    names: frozenset[str]
    links: SyncOutcome | None
    access: SyncOutcome | None

    @classmethod
    def from_statuses(
        cls,
        statuses: cabc.Mapping[str, RepositoryStatus],
        links: SyncOutcome | None,
        access: SyncOutcome | None,
    ) -> ReadableRepositories:
        """Keep the cached repositories without a known refusal.

        Returns
        -------
        ReadableRepositories
            Names eligible for direct reads, with the refresh outcomes.
        """
        names = frozenset(
            name
            for name, status in statuses.items()
            if status in {RepositoryStatus.ACCESSIBLE, RepositoryStatus.UNKNOWN}
        )
        return cls(names, links, access)

    @property
    def is_known(self) -> bool:
        """Whether Lody answered, so that a missing name proves absence."""
        return self.links is None or self.links.error_category is None

    def listable(self, rows: list[IssueRecord]) -> list[IssueRecord]:
        """Keep the cached rows that this workspace may list.

        Judge availability by these rows. The cache also holds issues of other
        workspaces, which must not make a failed read look answered.

        Returns
        -------
        list[IssueRecord]
            Rows of the linked repositories, in their given order.
        """
        return [row for row in rows if row.repository in self.names]

    @property
    def failures(self) -> tuple[SyncOutcome, ...]:
        """Failed refreshes, without the sync times of data that they describe."""
        return tuple(
            dc.replace(item, synced_at=None)
            for item in (self.links, self.access)
            if item is not None and item.error_category is not None
        )

    def unlisted(self, payload: dict[str, object]) -> StudioResponse:
        """Answer for a repository outside ``names``.

        Returns
        -------
        StudioResponse
            Absent, or unavailable when Lody could not list the links.
        """
        if self.is_known:
            return StudioResponse(payload, "absent")
        return studio_response(payload, (self.links,), is_empty=True)
