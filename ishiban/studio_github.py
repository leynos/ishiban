"""GitHub App installation, open-issue, and comment sync for Ishiban Studio."""

import dataclasses as dc
import json
import re
import typing as typ
from http import HTTPStatus

import sqlalchemy as sa

from ishiban.github_app_config import GitHubAppError, GitHubRateLimitError
from ishiban.protocol import ProtocolError
from ishiban.storage.remote_cache import (
    DEFAULT_GITHUB_HOST,
    RemoteCacheStore,
    SyncWatermark,
    utc_now_iso,
)
from ishiban.storage.remote_cache_queries import (
    CachedInstallationWrite,
    replace_issue_comments,
    upsert_installation,
    upsert_issues,
)
from ishiban.studio_github_readers import (
    ISSUE_DETAIL_QUERY,
    ISSUES_LIST_QUERY,
    classify_repo_access,
    decode_graphql_comments,
    issue_from_graphql_node,
    read_cached_issue_detail,
    read_cached_repositories,
    record_graphql_quota,
)
from ishiban.studio_lody import SyncOutcome, future_utc_iso, record_sync_failure

if typ.TYPE_CHECKING:
    from ishiban.github_app_auth import InstallationInfo
    from ishiban.github_app_transport import GitHubAppTransport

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
MAX_SELECTED_REPO_PAGES = 20
PAGE_SIZE = 100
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


def _error_category_and_retry(error: BaseException) -> tuple[str, int | None]:
    """Extract fixed ADR 0011 category and optional retry delay from an error.

    Returns
    -------
    tuple[str, int | None]
        Diagnostic category and optional retry delay in seconds.
    """
    match error:
        case GitHubRateLimitError():
            return error.category, error.retry_after_seconds
        case GitHubAppError():
            return error.category, None
        case TimeoutError():
            return "deadline", None
        case _:
            return "protocol", None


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
        now = utc_now_iso()
        try:
            await self._store.ensure_github_app_id(self._transport.app_id)
            installations = await self._transport.list_installations()
            selected_repos = await self._fetch_selected_repositories(installations)
        except _SYNC_ERRORS as error:
            return await self._failure("github_app_installations", workspace_id, error)
        await self._persist_installations_and_access(
            workspace_id, installations, selected_repos, now
        )
        await self._store.write_watermark(
            SyncWatermark(
                resource_kind="github_app_installations",
                scope_key=workspace_id,
                fetched_at=now,
                expires_at=future_utc_iso(INSTALLATIONS_TTL_SECONDS),
                last_status="ok",
            )
        )
        return SyncOutcome(freshness="refreshed")

    async def _fetch_selected_repositories(
        self, installations: tuple[InstallationInfo, ...]
    ) -> dict[int, set[str]]:
        """Paginate ``GET /installation/repositories`` for ``'selected'`` installs.

        Returns
        -------
        dict[int, set[str]]
            Normalized ``owner/name`` repository sets keyed by ``installation_id``.
        """
        selected: dict[int, set[str]] = {}
        for info in installations:
            if info.is_suspended or info.repository_selection != "selected":
                continue
            repos: set[str] = set()
            for page in range(1, MAX_SELECTED_REPO_PAGES + 1):
                resp = await self._transport.get_rest(
                    info.account_login,
                    f"/installation/repositories?per_page=100&page={page}",
                )
                payload = json.loads(resp.body)
                items = payload.get("repositories") if isinstance(payload, dict) else []
                if not isinstance(items, list) or not items:
                    break
                for entry in items:
                    if isinstance(entry, dict) and entry.get("full_name"):
                        repos.add(str(entry["full_name"]).lower())
                if len(items) < PAGE_SIZE:
                    break
            selected[info.installation_id] = repos
        return selected

    async def _persist_installations_and_access(
        self,
        workspace_id: str,
        installations: tuple[InstallationInfo, ...],
        selected_repos: dict[int, set[str]],
        now: str,
    ) -> None:
        """Upsert installations, update repo access, and purge revoked private rows."""
        by_owner = {info.account_login.lower(): info for info in installations}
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
        async with self._store.engine.begin() as conn:
            repo_rows = (
                await conn.execute(
                    sa.text(
                        "SELECT r.repository, r.is_private "
                        "FROM workspace_repositories w "
                        "JOIN github_repositories r "
                        "  ON r.github_host = w.github_host "
                        " AND r.repository = w.repository "
                        "WHERE w.workspace_id = :ws"
                    ),
                    {"ws": workspace_id},
                )
            ).mappings()
            for row in repo_rows:
                repo = str(row["repository"]).lower()
                owner = repo.split("/", 1)[0]
                iid, status = classify_repo_access(
                    repo, by_owner.get(owner), selected_repos
                )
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
                if bool(row["is_private"]) and status != "accessible":
                    await conn.execute(
                        sa.text(
                            "DELETE FROM github_issues "
                            "WHERE github_host = :host AND repository = :repo"
                        ),
                        {"host": DEFAULT_GITHUB_HOST, "repo": repo},
                    )

    async def _failure(self, kind: str, key: str, error: Exception) -> SyncOutcome:
        """Retain the last usable data on a failed refresh.

        Returns
        -------
        SyncOutcome
            Redacted error for the browser.
        """
        failure = _error_category_and_retry(error)
        await record_sync_failure(self._store, kind, key, failure)
        return SyncOutcome(freshness="stale", error_category=failure[0])

    async def sync_repository_issues(self, repository: str) -> SyncOutcome:
        """Revalidate the most recently updated open issues.

        Returns
        -------
        SyncOutcome
            Revalidated on 304, refreshed on success or stale on failure.
        """
        owner, name = parse_repo_slug(repository)
        key = f"{owner}/{name}"
        kind = "github_issues_list"
        wm = await self._store.read_watermark(kind, key)
        try:
            probe = await self._transport.get_rest(
                owner,
                f"/repos/{key}/issues?state=open&sort=updated&per_page=100",
                etag=wm.etag if wm else None,
            )
            unchanged = probe.status_code == HTTPStatus.NOT_MODIFIED and wm is not None
            if not unchanged:
                await self._fetch_open_issues(owner, name)
        except _SYNC_ERRORS as error:
            return await self._failure(kind, key, error)
        await self._store.write_watermark(
            SyncWatermark(
                resource_kind=kind,
                scope_key=key,
                etag=wm.etag if unchanged and wm else probe.etag,
                fetched_at=utc_now_iso(),
                expires_at=future_utc_iso(ISSUES_TTL_SECONDS),
                last_status="not_modified" if unchanged else "ok",
            )
        )
        return SyncOutcome(freshness="revalidated" if unchanged else "refreshed")

    async def _fetch_open_issues(self, owner: str, name: str) -> None:
        """Replace the bounded open list only after a complete response.

        Raises
        ------
        ProtocolError
            If the provider omits or malforms the issue list.
        """
        resp = await self._transport.execute_graphql(
            owner, ISSUES_LIST_QUERY, variables={"owner": owner, "name": name}
        )
        await record_graphql_quota(self._store, f"{owner}/{name}", resp.rate_limit)
        nodes = _repository_field(resp.body, "issues").get("nodes")
        if not isinstance(nodes, list) or not all(_valid_issue(item) for item in nodes):
            message = "Invalid issue list."
            raise ProtocolError(message)
        key = f"{owner}/{name}"
        now = utc_now_iso()
        writes = [
            issue_from_graphql_node(key, typ.cast("dict[str, object]", node), now)
            for node in nodes
        ]
        await upsert_issues(self._store, writes, replace_open_for=key)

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
        now = utc_now_iso()
        try:
            resp = await self._transport.execute_graphql(
                owner,
                ISSUE_DETAIL_QUERY,
                variables={"owner": owner, "name": name, "number": issue_number},
            )
            await record_graphql_quota(self._store, f"{owner}/{name}", resp.rate_limit)
            node = _repository_field(resp.body, "issue")
            if not _valid_issue(node) or node["number"] != issue_number:
                message = "Unexpected issue identity."
                raise ProtocolError(message)
            await self._save_detail(f"{owner}/{name}", node, now)
        except _SYNC_ERRORS as error:
            return await self._failure(kind, key, error)
        await self._store.write_watermark(
            SyncWatermark(
                resource_kind=kind,
                scope_key=key,
                fetched_at=now,
                expires_at=future_utc_iso(ISSUES_TTL_SECONDS),
                last_status="ok",
            )
        )
        return SyncOutcome(freshness="refreshed")

    async def _save_detail(self, repo: str, node: dict[str, object], now: str) -> None:
        """Clear a removed combined prompt on the next detailed read."""
        comments, prompt, comment_id = decode_graphql_comments(node, now)
        issue = dc.replace(
            issue_from_graphql_node(repo, node, now),
            comments_synced_at=now,
            coderabbit_prompt_markdown=prompt,
            coderabbit_comment_id=comment_id,
        )
        await upsert_issues(self._store, [issue])
        await replace_issue_comments(self._store, repo, issue.issue_number, comments)


def _valid_issue(node: object) -> bool:
    """Check identity before replacing previously usable data.

    Returns
    -------
    bool
        Whether a positive issue number is present.
    """
    if not isinstance(node, dict):
        return False
    number = node.get("number")
    return type(number) is int and number > 0


def _repository_field(body: bytes, field: str) -> dict[str, object]:
    """Reject partial GraphQL errors, including HTTP 200 errors.

    Returns
    -------
    dict[str,object]
        Requested repository field.

    Raises
    ------
    ProtocolError
        On a missing or invalid object.
    """
    payload = json.loads(body)
    if isinstance(payload, dict) and not payload.get("errors"):
        for key in ("data", "repository", field):
            payload = payload.get(key)
            if not isinstance(payload, dict):
                break
        else:
            return payload
    message = "Malformed GitHub response."
    raise ProtocolError(message)
