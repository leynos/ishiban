"""GitHub App installation, open-issue, and comment sync for Ishiban Studio."""

import contextlib
import dataclasses as dc
import json
import logging
import re
import typing as typ
from http import HTTPStatus

import sqlalchemy as sa

from ishiban.github_app_config import (
    GitHubAppError,
    GitHubNotInstalledError,
)
from ishiban.github_app_limits import raise_for_graphql_limit
from ishiban.protocol import ProtocolError
from ishiban.storage.remote_cache import (
    DEFAULT_GITHUB_HOST,
    RemoteCacheStore,
    SyncWatermark,
)
from ishiban.storage.remote_cache_queries import (
    FORGET_REFUSED_SYNC,
    CachedInstallationWrite,
    forget_issue,
    forget_repository,
    save_issue_detail,
    upsert_installation,
    upsert_issues,
)
from ishiban.storage.remote_cache_watermarks import renew_watermark
from ishiban.studio_github_readers import (
    ISSUE_DETAIL_QUERY,
    ISSUES_LIST_QUERY,
    classify_repo_access,
    decode_graphql_comments,
    is_absent_issue,
    issue_from_graphql_node,
    read_cached_issue_detail,
    read_cached_repositories,
    record_graphql_quota,
)
from ishiban.studio_github_responses import (
    failure_category,
    is_identified_issue,
    repository_field,
)
from ishiban.studio_github_selection import (
    SelectionInventory,
    fetch_selected_repositories,
)
from ishiban.studio_lody import SyncOutcome, record_sync_failure
from ishiban.studio_lody_sync import PARTIAL_ACCESS

if typ.TYPE_CHECKING:
    from ishiban.github_app_auth import InstallationInfo
    from ishiban.github_app_transport import GitHubAppTransport

LOGGER = logging.getLogger(__name__)

__all__ = [
    "INSTALLATIONS_TTL_SECONDS",
    "ISSUES_TTL_SECONDS",
    "StudioGitHubSync",
    "parse_repo_slug",
    "read_cached_issue_detail",
    "read_cached_repositories",
]

INSTALLATIONS_TTL_SECONDS = 1_800
ISSUES_TTL_SECONDS = 300
_SYNC_ERRORS = (GitHubAppError, TimeoutError, ProtocolError, json.JSONDecodeError)


def parse_repo_slug(repository: str) -> tuple[str, str]:
    """Split and validate a normalized ``owner/name`` repository slug.

    Returns
    -------
    tuple[str, str]
        Lowercase ``(owner, name)`` pair.

    Raises
    ------
    ProtocolError
        If ``repository`` is not a valid ``owner/name`` slug.
    """
    cleaned = repository.strip().lower()
    owner, _, name = cleaned.partition("/")
    if not re.fullmatch(r"[a-z0-9-]+/[a-z0-9_.-]+", cleaned) or ".." in cleaned:
        message = "Invalid GitHub repository slug."
        raise ProtocolError(message)
    return owner, name


class StudioGitHubSync:
    """Read-through GitHub App sync adapter backed by :class:`RemoteCacheStore`."""

    def __init__(self, store: RemoteCacheStore, transport: GitHubAppTransport) -> None:
        """Bind one remote cache store and shared GitHub App transport."""
        self._store = store
        self._transport = transport

    async def sync_installations(self, workspace_id: str) -> SyncOutcome:
        """Discover installations and reconcile access for workspace repositories.

        Returns
        -------
        SyncOutcome
            ``refreshed`` on success or ``stale`` with redacted category on error.
        """
        kind = "github_app_installations"
        now = self._store.clock.now_iso()
        try:
            await self._store.ensure_github_app_id(
                self._transport.app_id, self._transport.api_base_url
            )
            installations = await self._transport.list_installations()
            inventory = await fetch_selected_repositories(
                self._transport, installations
            )
        except _SYNC_ERRORS as error:
            return await self._failure(kind, workspace_id, error)
        await self._persist_installations_and_access(installations, inventory, now)
        if inventory.failed:
            failure = (PARTIAL_ACCESS, inventory.retry_after_seconds)
            await record_sync_failure(self._store, kind, workspace_id, failure)
            return SyncOutcome(
                freshness="stale",
                error_category=PARTIAL_ACCESS,
                unverified_owners=frozenset(
                    info.account_login.lower()
                    for info in installations
                    if info.installation_id in inventory.failed
                ),
            )
        await self._store.write_watermark(
            SyncWatermark(
                resource_kind=kind,
                scope_key=workspace_id,
                fetched_at=now,
                expires_at=self._store.clock.after_iso(INSTALLATIONS_TTL_SECONDS),
                last_status="ok",
            )
        )
        return SyncOutcome(freshness="refreshed")

    async def _persist_installations(
        self, installations: tuple[InstallationInfo, ...], now: str
    ) -> None:
        """Store each installation, for access decisions to refer to."""
        for info in installations:
            await upsert_installation(
                self._store,
                CachedInstallationWrite(
                    installation_id=info.installation_id,
                    app_id=self._transport.app_id,
                    account_login=info.account_login,
                    account_type=info.account_type,
                    repository_selection=info.repository_selection,
                    is_suspended=info.is_suspended,
                    fetched_at=now,
                ),
            )

    async def _persist_installations_and_access(
        self,
        installations: tuple[InstallationInfo, ...],
        inventory: SelectionInventory,
        now: str,
    ) -> None:
        """Upsert installations, update repo access, and purge revoked private rows.

        This covers each cached repository, not only the linked ones. Otherwise
        an unlinked repository would keep its access and its text for a relink.
        """
        by_owner = {info.account_login.lower(): info for info in installations}
        await self._persist_installations(installations, now)
        purged = 0
        async with contextlib.AsyncExitStack() as purges, self._store.write() as conn:
            repo_rows = (
                await conn.execute(
                    sa.text(
                        "SELECT repository, is_private FROM github_repositories "
                        "WHERE github_host = :host"
                    ),
                    {"host": DEFAULT_GITHUB_HOST},
                )
            ).mappings()
            for row in repo_rows:
                repo = str(row["repository"]).lower()
                owner = repo.split("/", 1)[0]
                info = by_owner.get(owner)
                if info is not None and info.installation_id in inventory.failed:
                    continue
                iid, status = classify_repo_access(repo, info, inventory.selected)
                await conn.execute(
                    sa.text(
                        "UPDATE github_repositories "
                        "SET installation_id = :iid, access_status = :status, "
                        "fetched_at = :now "
                        "WHERE github_host = :host AND repository = :repo"
                    ),
                    {
                        "iid": iid,
                        "status": status,
                        "now": now,
                        "host": DEFAULT_GITHUB_HOST,
                        "repo": repo,
                    },
                )
                if status == "accessible":
                    await conn.execute(FORGET_REFUSED_SYNC, {"repo": repo})
                elif row["is_private"]:
                    self._store.roadmap_access.purging(purges, repo)
                    purged += await forget_repository(conn, repo)
        if purged:
            LOGGER.warning("Remote cache purged reason=access_revoked rows=%d", purged)

    async def _failure(self, kind: str, key: str, error: Exception) -> SyncOutcome:
        """Retain the last usable data on a failed refresh.

        Returns
        -------
        SyncOutcome
            Redacted error for the browser.
        """
        failure = failure_category(error)
        await record_sync_failure(self._store, kind, key, failure)
        return SyncOutcome(freshness="stale", error_category=failure[0])

    async def sync_repository_issues(self, repository: str) -> SyncOutcome:
        """Revalidate the most recently updated open issues.

        Returns
        -------
        SyncOutcome
            Revalidated on 304, refreshed on success, or stale on failure or
            while access to a private repository is unproven.
        """
        owner, name = parse_repo_slug(repository)
        key = f"{owner}/{name}"
        kind = "github_issues_list"
        # A closure must change this page too, so it lists issues in every state.
        wm = await self._store.read_watermark(kind, key)
        etag = wm.etag if wm else None
        try:
            probe = await self._transport.get_rest(
                owner,
                f"/repos/{key}/issues?state=all&sort=updated&per_page=100",
                etag=etag,
            )
            renewed = self._list_mark(key, etag, "not_modified")
            is_unchanged = probe.status_code == HTTPStatus.NOT_MODIFIED
            if is_unchanged and await renew_watermark(self._store, renewed):
                return SyncOutcome(freshness="revalidated")
            is_stored = await self._fetch_open_issues(key, probe.etag)
        except _SYNC_ERRORS as error:
            return await self._failure(kind, key, error)
        if not is_stored:
            # Recording success here would make a later 304 look like an empty list.
            return await self._failure(kind, key, _unproven_access())
        return SyncOutcome(freshness="refreshed")

    def _list_mark(self, key: str, etag: str | None, status: str) -> SyncWatermark:
        """Date a successful check of one repository's issue list.

        Returns
        -------
        SyncWatermark
            Watermark that expires after the list's normal reuse time.
        """
        return SyncWatermark(
            resource_kind="github_issues_list",
            scope_key=key,
            etag=etag,
            fetched_at=self._store.clock.now_iso(),
            expires_at=self._store.clock.after_iso(ISSUES_TTL_SECONDS),
            last_status=status,
        )

    async def _fetch_open_issues(self, key: str, etag: str | None) -> bool:
        """Replace the bounded open list only after a complete response.

        ``etag`` identifies the listing for the next probe.

        Returns
        -------
        bool
            Whether the cache accepted the issues.

        Raises
        ------
        ProtocolError
            If the provider omits or malforms the issue list.
        """
        owner, name = key.split("/")
        body = await self._query(ISSUES_LIST_QUERY, {"owner": owner, "name": name})
        nodes = repository_field(body, "issues").get("nodes")
        if not isinstance(nodes, list) or not all(
            is_identified_issue(item) for item in nodes
        ):
            message = "Invalid issue list."
            raise ProtocolError(message)
        now = self._store.clock.now_iso()
        writes = [
            issue_from_graphql_node(key, typ.cast("dict[str, object]", node), now)
            for node in nodes
        ]
        return await upsert_issues(
            self._store,
            writes,
            replace_open_for=key,
            watermark=self._list_mark(key, etag, "ok"),
        )

    async def _query(self, query: str, variables: dict[str, object]) -> bytes:
        """Run one repository query and share the quota that it reports.

        Returns
        -------
        bytes
            Response body, once it is known not to be a rate-limit refusal.
        """
        owner = str(variables["owner"])
        resp = await self._transport.execute_graphql(owner, query, variables=variables)
        await record_graphql_quota(
            self._store, f"{owner}/{variables['name']}", resp.rate_limit
        )
        raise_for_graphql_limit(resp, self._store.clock.read())
        return resp.body

    async def sync_issue_detail(
        self, repository: str, issue_number: int
    ) -> SyncOutcome:
        """Fetch a single issue and its comments together.

        Returns
        -------
        SyncOutcome
            Freshness of the requested issue.

        Raises
        ------
        ProtocolError
            For a malformed repository slug.
        """
        owner, name = parse_repo_slug(repository)
        key = f"{owner}/{name}#{issue_number}"
        kind = "github_issue_comments"
        now = self._store.clock.now_iso()
        try:
            body = await self._query(
                ISSUE_DETAIL_QUERY,
                {"owner": owner, "name": name, "number": issue_number},
            )
            if is_absent_issue(body):
                await forget_issue(self._store, f"{owner}/{name}", issue_number)
                return SyncOutcome(
                    freshness="refreshed", synced_at=now, is_confirmed_absent=True
                )
            node = repository_field(body, "issue")
            if not is_identified_issue(node) or node["number"] != issue_number:
                message = "Unexpected issue identity."
                raise ProtocolError(message)
            is_stored = await self._save_detail(f"{owner}/{name}", node, now)
        except _SYNC_ERRORS as error:
            return await self._failure(kind, key, error)
        if not is_stored:
            return await self._failure(kind, key, _unproven_access())
        return SyncOutcome(freshness="refreshed")

    async def _save_detail(self, repo: str, node: dict[str, object], now: str) -> bool:
        """Clear a removed combined prompt on the next detailed read.

        Returns
        -------
        bool
            Whether the cache accepted the issue.
        """
        comments, prompt, comment_id = decode_graphql_comments(node, now)
        issue = dc.replace(
            issue_from_graphql_node(repo, node, now),
            comments_synced_at=now,
            coderabbit_prompt_markdown=prompt,
            coderabbit_comment_id=comment_id,
        )
        mark = SyncWatermark(
            resource_kind="github_issue_comments",
            scope_key=f"{repo}#{issue.issue_number}",
            fetched_at=now,
            expires_at=self._store.clock.after_iso(ISSUES_TTL_SECONDS),
            last_status="ok",
        )
        return await save_issue_detail(self._store, issue, comments, watermark=mark)


def _unproven_access() -> GitHubNotInstalledError:
    """Name the refusal to cache a private repository without proven access.

    Returns
    -------
    GitHubNotInstalledError
        Failure that a later successful access check clears.
    """
    return GitHubNotInstalledError("Private repository access is unproven.")
