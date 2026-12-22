"""Check public board navigation against the Lody native and web contracts.

Exercise route publication through BoardQueries and consume the same rows
in dashboard exports. Synthetic malformed families isolate each scope guard.
"""

import string
from unittest import mock

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from test_dashboard_dump import _sample_session
from test_dashboard_dump_review import _dump, _only_task

from ishiban.api_readers import ApiReaders
from ishiban.board_navigation import BoundSession, NativeDestination, session_access
from ishiban.board_presentation import BoardPresentation, View
from ishiban.board_queries import BoardQueries
from ishiban.lody_links import is_native_linkable, native_lody_url
from ishiban.public_projection import public_board_session
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef


def _export(root: View, child: View) -> object:
    """Export a family with a known active tab.

    Returns
    -------
    object
        The selected child's link or None if either route is unavailable.
    """
    task = _only_task(_dump([root, child]))
    assert task["activitySessionId"] == "child", "Exercise the selected tab."
    return task["lodyUrl"]


def _family() -> tuple[View, View]:
    """Prepare two compatible web destinations in one snapshot.

    Returns
    -------
    tuple[View, View]
        Root and more recent child carrying independent external IDs.
    """
    root = _sample_session("root", state="idle")
    child = _sample_session("child", parent_id="root")
    child["createdAt"] = "2026-12-10T10:00:00Z"
    for row in (root, child):
        row.update(
            providerInstance="local",
            supportedActions=["open"],
            navigation={
                "kind": "lody-web",
                "workspace": "team",
                "externalId": f"external-{row['sessionId']}",
            },
        )
    return root, child


@pytest.mark.parametrize(
    ("member", "change"),
    [
        (1, {"providerInstance": "other"}),
        (
            1,
            {
                "navigation": {
                    "kind": "lody-native",
                    "workspace": "team",
                    "externalId": "tab",
                }
            },
        ),
        (
            1,
            {
                "navigation": {
                    "kind": "lody-web",
                    "workspace": "other",
                    "externalId": "tab",
                }
            },
        ),
        (0, {"supportedActions": ["agent"]}),
        (1, {"supportedActions": ["agent"]}),
    ],
)
def test_incompatible_routes_cannot_open_a_family(member: int, change: View) -> None:
    """Each owner, route and operation check independently blocks the export."""
    pair = _family()
    assert _export(*pair) == (
        "https://lody.ai/team/sessions/external-root?tab=session%3Aexternal-child"
    ), "The unchanged family must have an openable route."
    pair[member].update(change)
    assert _export(*pair) is None, "Never fall back to a legacy destination."


@pytest.mark.parametrize("workspace", ["other", "ws-review"])
@pytest.mark.parametrize("tab", ["tab_1", "origin/id", ".", ".."])
def test_export_requires_a_native_tab_in_this_workspace(
    workspace: str, tab: str
) -> None:
    """A matching pair still needs the local workspace and a parseable native ID."""
    root, child = _family()
    for row, key in ((root, "parent"), (child, tab)):
        row["navigation"] = {
            "kind": "lody-native",
            "workspace": workspace,
            "externalId": key,
        }
    expected = (
        "lody://session/tab_1?workspace=ws-review"
        if workspace == "ws-review" and tab == "tab_1"
        else None
    )
    assert _export(root, child) == expected, "Validate both workspace and tab."


async def _project(external_id: str, workspace: str, slug: str | None) -> View:
    """Resolve a legacy owner through the board's batched public projection.

    Returns
    -------
    View
        The session retaining all supported read actions.
    """
    owner = ExternalSessionRef(LEGACY_PROVIDER, workspace, external_id)
    registry = mock.Mock(owners=mock.AsyncMock(return_value={"child": owner}))
    board = BoardPresentation(
        BoardQueries(
            workspace, registry, ApiReaders(workspace_slug=slug), is_native_linkable
        )
    )
    _, child = _family()
    (row,) = await board.sessions([child])
    return row


@pytest.mark.asyncio
@pytest.mark.parametrize("dot", [".", ".."])
async def test_web_dot_is_only_openable_in_the_tab_query(dot: str) -> None:
    """Preserve dot tab IDs while preventing URL normalization of the web root."""
    root, _ = _family()
    root["providerInstance"] = LEGACY_PROVIDER
    child = await _project(dot, "ws-review", "team")
    assert _export(root, child) == (
        f"https://lody.ai/team/sessions/external-root?tab=session%3A{dot}"
    ), "A query parameter cannot normalize away the root path."
    root["navigation"] = child["navigation"]
    assert _export(root, child) is None, "Never emit a dot path segment."


_NATIVE = string.ascii_letters + string.digits + "_-"
_KEY = st.one_of(st.text(min_size=1), st.text(alphabet=_NATIVE, min_size=1))


@pytest.mark.asyncio
@given(key=_KEY, workspace=_KEY)
@example(key="origin/id", workspace="w1")
@example(key="ses_1", workspace="w1")
@example(key="ses_1", workspace="a/b")
@example(key="ses_1", workspace="a" * 8192)
async def test_native_open_matches_the_lody_parser(key: str, workspace: str) -> None:
    """Offer native navigation only for unescaped IDs within Lody's URL bound."""
    row = await _project(key, workspace, None)
    url = f"lody://session/{key}?workspace={workspace}"
    valid = (
        set(key + workspace) <= set(_NATIVE) and len(url) <= 8192 and len(key) <= 256
    )
    expected = {"kind": "lody-native", "externalId": key, "workspace": workspace}
    assert row["navigation"] == (expected if valid else None), (
        "Publish only usable routes."
    )
    assert row["supportedActions"] == [
        "activity",
        "agent",
        "recency",
        "history",
        *(["open"] if valid else []),
    ], "Invalid native identifiers must not remove read capabilities."


@pytest.mark.parametrize(("length", "accepted"), [(8192, True), (8193, False)])
def test_native_length_is_an_encoding_limit(length: int, *, accepted: bool) -> None:
    """The export and board adapters enforce the same native URL length."""
    prefix = "lody://session/s1?workspace="
    workspace = "a" * (length - len(prefix))
    owner = ExternalSessionRef(LEGACY_PROVIDER, workspace, "s1")
    access = session_access(owner, workspace, ApiReaders(), is_native_linkable)
    assert isinstance(access, BoundSession), "The registered owner is available."
    destination = NativeDestination(workspace, "s1") if accepted else None
    assert access.destination == destination, "Advertise only encodable targets."
    assert ("open" in access.operations) == accepted, "The domain grants open."
    expected = prefix + workspace if accepted else None
    assert native_lody_url("s1", workspace) == expected, "Check the adapter limit."
    row = public_board_session({}, access)
    assert (row["navigation"] is not None) == accepted, "Advertise usable links only."
    expected_actions = ["activity", "agent", "recency", "history"]
    if accepted:
        expected_actions.append("open")
    assert row["supportedActions"] == expected_actions, "Keep other reads available."
