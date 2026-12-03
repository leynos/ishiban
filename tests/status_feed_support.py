"""Shared snapshot constructors for status feed tests."""

import datetime as dt
import re

from ishiban.status_feed import FeedOptions, build_status_feed, render_feed_page

EXPORTED_AT = dt.datetime(2026, 12, 3, 10, 0, 0, tzinfo=dt.UTC)
RECENT_WRITE = "2026-12-03T09:58:00.000+00:00"
_LINK = re.compile(r"https://[^\s\"<]+")


def session(session_id: str = "s1", **fields: object) -> dict[str, object]:
    """Build one retained projection, including fields the feed must not copy.

    Returns
    -------
    dict[str, object]
        A public session projection overridden by ``fields``.
    """
    return {
        "sessionId": session_id,
        "machineId": "private-machine",
        "title": "Compiler repair",
        "archived": False,
        "removed": False,
        "state": "running",
        "source": "persisted",
        "freshness": "synced",
        "repoFullName": "leynos/ishiban",
        "parentSessionId": None,
        "createdAt": None,
        "branchName": "fix-compiler",
        "stage": "building",
        "stageReason": "One non-plan PR is a draft.",
        "pullRequests": [
            {
                "url": "https://github.com/leynos/ishiban/pull/7",
                "title": "Repair the compiler",
                "status": "draft",
            }
        ],
        "latestTurn": {"userTurnId": "private-turn", "state": "running"},
        "activeTurns": [{"userTurnId": "private-turn", "state": "running"}],
        "lastEvidenceGeneration": 3,
        "lastMetadataGeneration": 3,
        "lastObservedAt": 1_700_000_000_000,
        "lastEventId": 9,
        **fields,
    }


def workspace_snapshot(
    *sessions: dict[str, object], **collector: object
) -> dict[str, object]:
    """Build a workspace snapshot with a following collector by default.

    Returns
    -------
    dict[str, object]
        The snapshot shape returned by the store.
    """
    return {
        "version": 1,
        "workspaceId": "w1",
        "cursor": 12,
        "collector": {
            "state": "following",
            "generation": 3,
            "lastError": None,
            "lastReceivedAt": "2026-12-03T09:40:00.000+00:00",
            **collector,
        },
        "sessions": list(sessions),
    }


def options(*, include_archived: bool = False) -> FeedOptions:
    """Fix the export instant so derived evidence is deterministic.

    Returns
    -------
    FeedOptions
        Options for the ``leynos`` workspace at ``EXPORTED_AT``.
    """
    return FeedOptions(
        workspace_slug="leynos",
        exported_at=EXPORTED_AT,
        include_archived=include_archived,
    )


def without_links(text: str) -> str:
    """Replace every link with a placeholder so snapshots hold no live URLs.

    Exact destinations are asserted directly in the link and page tests; a
    snapshot only needs to show where a link appears.

    Returns
    -------
    str
        The text with each ``https`` destination replaced by ``<link>``.
    """
    return _LINK.sub("<link>", text)


def rendered_page(*sessions: dict[str, object], **collector: object) -> str:
    """Render the page for the supplied sessions and collector overrides.

    Returns
    -------
    str
        The complete HTML document for a feed built at ``EXPORTED_AT``.
    """
    source = workspace_snapshot(*sessions, **collector)
    return render_feed_page(build_status_feed(source, RECENT_WRITE, options()))
