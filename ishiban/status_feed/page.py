"""Render the exported feed as one self-contained, script-free HTML page.

The page repeats ``latest.json`` for people. It loads no external asset and
runs no script, so it can be served from a private bucket under a strict
content security policy. Every dynamic value is escaped, and only ``https``
and ``lody`` destinations become links.
"""

import html
import typing as typ

if typ.TYPE_CHECKING:
    from ishiban.status_feed.model import FeedSession, StatusFeed

_LINK_SCHEMES = ("https://", "lody://")
_STATE_ORDER = {"waiting": 0, "running": 1, "pending": 2, "idle": 3}
_STYLE = """
:root { color-scheme: light dark; font-family: system-ui, sans-serif; }
body { margin: 1.5rem; line-height: 1.4; }
table { border-collapse: collapse; width: 100%; }
th, td { border-bottom: 1px solid color-mix(in srgb, currentColor 20%, transparent);
  padding: 0.4rem 0.6rem; text-align: left; vertical-align: top; }
.evidence { border: 2px solid; border-radius: 0.4rem; padding: 0.6rem 0.9rem; }
.evidence-current { border-color: #2e7d32; }
.evidence-degraded { border-color: #b26a00; }
.evidence-stale, .evidence-unavailable { border-color: #b3261e; }
.blocker { font-weight: 600; }
.muted { opacity: 0.7; }
"""
_COLUMNS = ("Task", "Repository", "Stage", "Activity", "Last progress", "Blocker")


def render_feed_page(feed: StatusFeed) -> str:
    """Render the feed as a complete HTML document.

    For example, a stale feed carries its evidence status and reason in a
    banner above the task table, beside the export time.

    Returns
    -------
    str
        The UTF-8 text of ``index.html``.
    """
    evidence = feed.evidence
    exported_at = _text(feed.exported_at)
    rows = "\n".join(_row(session) for session in sorted(feed.sessions, key=_order))
    heading = "".join(f'<th scope="col">{column}</th>' for column in _COLUMNS)
    return f"""<!doctype html>
<html lang="en-GB">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>Ishiban status: {_text(feed.workspace_slug)}</title>
<style>{_STYLE}</style>
</head>
<body>
<h1>Ishiban status: {_text(feed.workspace_slug)}</h1>
<p>Exported at <time datetime="{exported_at}">{exported_at}</time>.
If this time is more than {evidence.stale_after_seconds} seconds old, the export
has stopped and nothing below is current.</p>
<section class="evidence evidence-{_text(evidence.status)}" aria-label="Evidence">
<p><strong>Evidence: {_text(evidence.status)}.</strong> {_text(evidence.reason)}</p>
<p>Collector {_text(feed.collector.state)}, generation {feed.collector.generation}.
Last Lody observation: {_text(evidence.last_observation_at or "none")}.
Last journal write: {_text(evidence.last_journal_write_at or "none")}.</p>
</section>
<p>Tasks exported: {feed.counts.exported}.
Archived tasks omitted: {feed.counts.archived_omitted}.
Removed tasks omitted: {feed.counts.removed_omitted}.</p>
<table>
<caption>Task status at journal cursor {feed.cursor}</caption>
<thead><tr>{heading}</tr></thead>
<tbody>
{rows}
</tbody>
</table>
</body>
</html>
"""


def _text(value: str) -> str:
    """Escape one dynamic value for element content or a quoted attribute.

    Returns
    -------
    str
        The value with HTML metacharacters and quotes escaped.
    """
    return html.escape(value, quote=True)


def _anchor(url: str | None, label: str) -> str:
    """Link only trusted schemes; show anything else as inert text.

    Returns
    -------
    str
        An isolated external anchor, or the escaped label alone.

    Examples
    --------
    >>> _anchor("javascript:alert(1)", "PR")
    'PR'
    """
    if url is None or not url.startswith(_LINK_SCHEMES):
        return _text(label)
    return f'<a href="{_text(url)}" rel="noopener noreferrer">{_text(label)}</a>'


def _order(session: FeedSession) -> tuple[int, int, str, str]:
    """Sort blocked tasks first, then by activity, repository and identity.

    Returns
    -------
    tuple[int, int, str, str]
        A deterministic key, so unchanged evidence renders an unchanged page.
    """
    return (
        0 if session.blocker is not None else 1,
        _STATE_ORDER.get(session.state, len(_STATE_ORDER)),
        session.repo_full_name or "",
        session.session_id,
    )


def _row(session: FeedSession) -> str:
    """Render one task as a table row with its pull requests under the title.

    Returns
    -------
    str
        The escaped ``tr`` element.
    """
    requests = "".join(
        f"<br>{_anchor(request.url, request.title or request.url)} "
        f"{_muted(f'({request.status})')}"
        for request in session.pull_requests
    )
    blocker = (
        ""
        if session.blocker is None
        else f'<span class="blocker">{_text(session.blocker.summary)}</span>'
    )
    cells = (
        f"{_anchor(session.link, session.title or session.session_id)}{requests}",
        _text(session.repo_full_name or "") + _branch(session.branch_name),
        f"{_text(session.stage)}<br>{_muted(session.stage_reason)}",
        f"{_text(session.state)} {_muted(f'({session.freshness})')}",
        _text(session.last_progress_at or "unknown"),
        blocker,
    )
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def _branch(branch_name: str | None) -> str:
    """Render an optional branch beneath its repository.

    Returns
    -------
    str
        A muted line, or an empty string when no branch is known.
    """
    return "" if branch_name is None else f"<br>{_muted(branch_name)}"


def _muted(value: str) -> str:
    """Render secondary text that qualifies the value before it.

    Returns
    -------
    str
        The escaped value in a de-emphasized span.
    """
    return f'<span class="muted">{_text(value)}</span>'
