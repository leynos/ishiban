"""Bounded, read-only open PR catalogue for Issue-to-Prompt prerequisites."""

import asyncio
import dataclasses as dc
import datetime as dt
import json
import re
import typing as typ
from http import HTTPStatus

from ishiban.github_app_config import GitHubAppError, GitHubRateLimitError
from ishiban.protocol import ProtocolError
from ishiban.studio_github_responses import failure_category
from ishiban.studio_responses import StudioResponse

if typ.TYPE_CHECKING:
    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.storage.remote_cache_clock import CacheClock

_PAGE_SIZE = 100
_MAX_PAGES = 3
_TTL = dt.timedelta(minutes=5)
_FAILURE_BACKOFF = dt.timedelta(minutes=5)
_PROTOCOL_ERROR = "Invalid open pull-request catalogue."
_ENTRY_ERROR = "Invalid open pull-request entry."
_IDENTITY_ERROR = "Invalid open pull-request identity."
_RESPONSE_ERROR = "Unexpected open pull-request response."


@dc.dataclass(frozen=True, slots=True)
class _Snapshot:
    """Hold a dated list without persisting unneeded PR text in the journal."""

    rows: list[dict[str, object]]
    synced_at: str
    expires_at: dt.datetime
    is_truncated: bool


def _is_current(snapshot: _Snapshot | None, now: dt.datetime) -> bool:
    """Check a dated list without equating existence with freshness.

    Returns
    -------
    bool
        Whether the provider list is still inside its five-minute TTL.
    """
    return snapshot is not None and now < snapshot.expires_at


def _valid_head_ref(value: str) -> bool:
    """Require one literal branch operand, for example ``feature/issue-42``.

    Returns
    -------
    bool
        Whether the head can safely enter a copied prompt and command.
    """
    return (
        bool(re.fullmatch(r"[a-zA-Z0-9_./-]+", value))
        and not any(part in value for part in ("..", "//"))
        and not value.startswith("-")
    )


def _open_node(node: object) -> dict[str, object]:
    """Require the provider to identify an open pull request.

    Returns
    -------
    dict[str, object]
        The untrusted fields of one open PR.

    Raises
    ------
    ProtocolError
        If the provider returned another shape or state.
    """
    if not isinstance(node, dict):
        raise ProtocolError(_ENTRY_ERROR)
    if node.get("state") != "open":
        raise ProtocolError(_ENTRY_ERROR)
    return typ.cast("dict[str, object]", node)


def _identity(node: dict[str, object]) -> tuple[int, str, object]:
    """Require a positive number and title from one open REST node.

    Returns
    -------
    tuple[int, str, object]
        Validated identity and untrusted head field.

    Raises
    ------
    ProtocolError
        If the provider entry lacks its identity.
    """
    number, title = node.get("number"), node.get("title")
    if type(number) is not int or number < 1:
        raise ProtocolError(_IDENTITY_ERROR)
    if not isinstance(title, str):
        raise ProtocolError(_IDENTITY_ERROR)
    return number, title, node.get("head")


def _pr_row(
    repository: str,
    node: dict[str, object],
    identity: tuple[int, str, object],
    ref: str,
) -> dict[str, object]:
    """Project a validated same-repository head for both read surfaces.

    Returns
    -------
    dict[str, object]
        Copyable PR number, title, ref, state and draft fact.
    """
    return {
        "repository": repository,
        "number": identity[0],
        "title": identity[1],
        "headRef": ref,
        "state": "open",
        "isDraft": node.get("draft") is True,
    }


def _local_head(head: object, repository: str) -> str | None:
    """Exclude forked, deleted and unsafe head refs.

    Returns
    -------
    str or None
        A branch in the linked repository, if one is available.
    """
    if not isinstance(head, dict):
        return None
    ref = head.get("ref")
    source = head.get("repo")
    if not isinstance(ref, str) or not isinstance(source, dict):
        return None
    if str(source.get("full_name", "")).lower() != repository:
        return None
    return ref if _valid_head_ref(ref) else None


def _decode_page(nodes: list[object], repository: str) -> list[dict[str, object]]:
    """Keep only identified open same-repository heads, including drafts.

    Returns
    -------
    list[dict[str, object]]
        Sanitized prerequisite facts for the UI and MCP surface.
    """
    rows: list[dict[str, object]] = []
    for node in nodes:
        current = _open_node(node)
        identity = _identity(current)
        ref = _local_head(identity[2], repository)
        if ref is None:
            continue
        rows.append(_pr_row(repository, current, identity, ref))
    return rows


class OpenPullRequests:
    """Cache one bounded provider read per repo and share concurrent callers."""

    def __init__(self, clock: CacheClock) -> None:
        """Use the Studio clock for deterministic freshness and refusal tests."""
        self._clock = clock
        self._snapshots: dict[str, _Snapshot] = {}
        self._retry_at: dict[str, tuple[dt.datetime, str]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def read(
        self, repository: str, transport: GitHubAppTransport, *, refresh: bool
    ) -> StudioResponse:
        """Read open same-repository PRs with explicit stale and truncation facts.

        Returns
        -------
        StudioResponse
            A current catalogue, a stale snapshot, or an unavailable result.
        """
        async with self._locks.setdefault(repository, asyncio.Lock()):
            now = self._clock.read()
            cached = self._snapshots.get(repository)
            retry = self._retry_at.get(repository)
            if retry is not None and now < retry[0]:
                return self._frame(repository, cached, "stale", retry[1])
            is_current = _is_current(cached, now)
            if is_current and not refresh:
                return self._frame(repository, cached, "cached", None)
            try:
                rows, is_truncated = await self._fetch(repository, transport)
            except (
                GitHubAppError,
                TimeoutError,
                ProtocolError,
                json.JSONDecodeError,
                UnicodeDecodeError,
            ) as error:
                return self._failed(repository, cached, now, error)
            self._retry_at.pop(repository, None)
            snapshot = _Snapshot(rows, self._clock.now_iso(), now + _TTL, is_truncated)
            self._snapshots[repository] = snapshot
            return self._frame(repository, snapshot, "refreshed", None)

    def _failed(
        self,
        repository: str,
        cached: _Snapshot | None,
        now: dt.datetime,
        error: Exception,
    ) -> StudioResponse:
        """Keep last-known rows unavailable while backing off a refused read.

        Returns
        -------
        StudioResponse
            Stale rows and a redacted failure category.
        """
        category, retry_after = failure_category(error)
        if isinstance(error, GitHubRateLimitError):
            wait = max(_FAILURE_BACKOFF, dt.timedelta(seconds=retry_after or 0))
        else:
            wait = dt.timedelta(seconds=30)
        self._retry_at[repository] = now + wait, category
        return self._frame(repository, cached, "stale", category)

    @staticmethod
    def _frame(
        repository: str,
        snapshot: _Snapshot | None,
        freshness: str,
        category: str | None,
    ) -> StudioResponse:
        """Retain stale rows but mark them unusable for a new base selection.

        Returns
        -------
        StudioResponse
            The shared UI/MCP shape and read status.
        """
        return StudioResponse(
            {
                "repository": repository,
                "pullRequests": snapshot.rows if snapshot else [],
                "freshness": freshness,
                "errorCategory": category,
                "syncedAt": snapshot.synced_at if snapshot else None,
                "isTruncated": snapshot.is_truncated if snapshot else False,
            },
            "found" if snapshot or category is None else "unavailable",
        )

    @staticmethod
    async def _fetch(
        repository: str, transport: GitHubAppTransport
    ) -> tuple[list[dict[str, object]], bool]:
        """Read at most three pages and state when the result may be partial.

        Returns
        -------
        tuple[list[dict[str, object]], bool]
            Listed same-repo heads and whether the page cap may hide more.

        Raises
        ------
        ProtocolError
            If a page has an unexpected shape or status.
        """
        owner = repository.partition("/")[0]
        rows: list[dict[str, object]] = []
        for page in range(1, _MAX_PAGES + 1):
            path = (
                f"/repos/{repository}/pulls?state=open"
                f"&per_page={_PAGE_SIZE}&page={page}"
            )
            response = await transport.get_rest(owner, path)
            if response.status_code != HTTPStatus.OK:
                raise ProtocolError(_RESPONSE_ERROR)
            decoded = json.loads(response.body)
            if not isinstance(decoded, list):
                raise ProtocolError(_PROTOCOL_ERROR)
            rows.extend(_decode_page(decoded, repository))
            if len(decoded) < _PAGE_SIZE:
                return rows, False
        return rows, True
