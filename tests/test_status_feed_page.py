"""The optional page renders the feed safely without scripts or assets."""

import re
import typing as typ

from status_feed_support import rendered_page, session, without_links

if typ.TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion


def test_page_is_self_contained_and_matches_reviewed_rendering(
    snapshot: SnapshotAssertion,
) -> None:
    """The page needs no network access and renders every exported fact."""
    page = rendered_page(session())
    assert "<script" not in page, "The page must not run any script."
    references = re.findall(r'(?:src|href)="([^"]*)"', page)
    assert references == [
        "https://lody.ai/leynos/sessions/s1",
        "https://github.com/leynos/ishiban/pull/7",
    ], "Only the task and its pull request may be referenced."
    assert without_links(page) == snapshot, (
        "The reviewed page layout must change deliberately."
    )


def test_page_announces_stale_evidence_before_the_tasks() -> None:
    """A stopped collector is announced above the task table."""
    page = rendered_page(session(), state="stopped")
    banner = re.search(r"<section.*?</section>", page, flags=re.DOTALL)
    assert banner is not None, "The page must carry an evidence banner."
    assert banner.group(0).splitlines()[:2] == [
        '<section class="evidence evidence-stale" aria-label="Evidence">',
        (
            "<p><strong>Evidence: stale.</strong> "
            "The collector is stopped, not attached to Lody.</p>"
        ),
    ], "Stale evidence is styled and explained in words."
    assert banner.end() < page.index("<table>"), (
        "The warning precedes the tasks it qualifies."
    )


def test_page_escapes_observed_text_and_refuses_unsafe_links() -> None:
    """Session-controlled text cannot inject markup or script URLs."""
    page = rendered_page(
        session(
            title='<img src=x onerror="alert(1)">',
            branchName="<b>branch</b>",
            pullRequests=[
                {"url": "javascript:alert(1)", "title": "Bad PR", "status": "open"}
            ],
        )
    )
    assert "<img" not in page, "Titles are escaped."
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in page, (
        "The escaped title remains readable."
    )
    assert "<b>branch</b>" not in page, "Branch names are escaped."
    assert "javascript:" not in page, "Unsafe URLs are neither linked nor shown."
    assert "Bad PR" in page, "The pull request is still listed as text."


def test_page_lists_blocked_tasks_first() -> None:
    """Tasks needing attention sort above healthy ones."""
    page = rendered_page(
        session("a-running", title="Healthy task"),
        session("z-waiting", title="Blocked task", state="waiting"),
    )
    assert page.index("Blocked task") < page.index("Healthy task"), (
        "A waiting task must appear before a running one."
    )
    assert "Lody reports the agent as waiting." in page, "The blocker is shown."
