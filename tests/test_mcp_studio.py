"""Check MCP parity for Studio reads and roadmap prompt operations."""

import typing as typ
from http import HTTPStatus
from unittest import mock

import pytest

from ishiban.mcp_contract import Tool, ToolError
from ishiban.mcp_studio import studio_tools
from ishiban.roadmap_bank import read_bank
from ishiban.roadmap_files import BankFiles
from ishiban.roadmap_resolution import RoadmapRevision
from ishiban.studio_roadmap import RoadmapRead
from ishiban.studio_service import IssueQueryFilters, StudioResponse

_TEMPLATE_SOURCE = "---\nfocus: shared\n---\n{{ focus }}"

if typ.TYPE_CHECKING:
    import pathlib

    from syrupy.assertion import SnapshotAssertion


def _tools_by_name(tools: list[Tool]) -> dict[str, Tool]:
    """Index tool names for readable invocation assertions.

    Returns
    -------
    dict[str, Tool]
        Every advertised tool keyed by its stable name.
    """
    return {tool.name: tool for tool in tools}


def _studio_mock() -> mock.Mock:
    """Build async service methods with harmless result payloads.

    Returns
    -------
    Mock
        A service double with each Studio read available for assertions.
    """
    service = mock.Mock()
    service.get_repositories = mock.AsyncMock(
        return_value=StudioResponse({"workspaceId": "ws-1", "repositories": []})
    )
    service.get_issues = mock.AsyncMock(
        return_value=StudioResponse({"repository": "a/b", "issues": []})
    )
    service.get_issue_detail = mock.AsyncMock(
        return_value=StudioResponse({"issue": {"comments": [{"body": "Review"}]}})
    )
    service.get_lody_catalogues = mock.AsyncMock(
        return_value=StudioResponse({"workspaceId": "ws-1", "machines": []})
    )
    service.get_roadmap = mock.AsyncMock(
        return_value=RoadmapRead("found", {"export": {"phases": []}})
    )
    service.get_execplan = mock.AsyncMock(
        return_value=StudioResponse({"plan": {"markdown": "# Plan"}})
    )
    return service


@pytest.fixture
def preview_request() -> dict[str, object]:
    """Supply valid task facts for each prompt-preview scenario.

    Returns
    -------
    dict[str, object]
        A valid MCP preview request whose template can be replaced by a test.
    """
    return {
        "repo": "a/b",
        "source": "{{ task.number }}",
        "options": "",
        "references": None,
        "task": {
            "number": "2.2.1",
            "text": "Write the preview.",
            "block": "- [ ] 2.2.1. Write the preview.",
            "checked": False,
            "path": "docs/roadmap.md",
            "sections": [],
        },
    }


async def _expect_tool_error(
    tool: Tool,
    args: dict[str, object],
    status: HTTPStatus,
    message: str,
) -> None:
    """Assert one tool rejects a request with its safe application response."""
    with pytest.raises(ToolError) as rejected:
        await tool.invoke(args)
    assert (rejected.value.status, rejected.value.message) == (status, message), (
        "Return the expected safe MCP error."
    )


def _build_tools(
    bank: BankFiles | None = None,
) -> tuple[mock.Mock, dict[str, Tool]]:
    """Bind fake Studio reads and optional prompt storage to the full tool list.

    Returns
    -------
    tuple[Mock, dict[str, Tool]]
        The service double and all tools keyed by their names.
    """
    studio = _studio_mock()
    return studio, _tools_by_name(studio_tools(studio, bank, "ws-1"))


def test_mcp_schemas_are_closed_and_match_ui_revision_choices() -> None:
    """Expose closed request objects and the three UI-supported revisions."""
    _, tools = _build_tools()
    schemas = [tools[name].schema for name in tools if name.startswith("studio_")]
    assert all(schema["additionalProperties"] is False for schema in schemas), (
        "Studio request objects must reject unknown fields."
    )
    roadmap_properties = typ.cast(
        "dict[str, dict[str, object]]", tools["studio_roadmap"].schema["properties"]
    )
    revision_enum = typ.cast("list[str]", roadmap_properties["revision"]["enum"])
    assert revision_enum == ["head", "main", "release"], (
        "Roadmap revision choices match the UI."
    )
    save_schema = tools["roadmap_prompt_save"].schema
    assert save_schema["type"] == "object", "MCP discovery needs a top-level object."
    alternatives = typ.cast("list[dict[str, object]]", save_schema["oneOf"])
    assert all(item["additionalProperties"] is False for item in alternatives), (
        "Both prompt save shapes must reject unknown fields."
    )


@pytest.mark.asyncio
async def test_tools_are_closed_and_forward_ui_equivalent_studio_arguments() -> None:
    """Studio tools call application services with the UI's read contract."""
    service, tools = _build_tools()
    expected_names = {
        "studio_repositories",
        "studio_issues",
        "studio_issue_detail",
        "studio_open_pull_requests",
        "studio_lody_catalogues",
        "studio_roadmap",
        "studio_step_excerpt",
        "studio_plan",
        "roadmap_prompt_bank",
        "roadmap_prompt_preview",
        "roadmap_prompt_save",
    }
    assert expected_names <= tools.keys(), "Expose all Studio and prompt-bank tools."
    providers = [tool for name, tool in tools.items() if name.startswith("studio_")]
    assert len(providers) == 7, "Check every provider-backed Studio tool."
    assert all(tool.writes for tool in providers), "Disclose possible refreshes."
    assert len(tools) == len(expected_names), "Do not publish unexpected tools."
    repositories = await tools["studio_repositories"].invoke({"refresh": True})
    detail = await tools["studio_issue_detail"].invoke({
        "repo": "a/b",
        "number": 12,
        "refresh": True,
    })
    service.get_issue_detail.assert_awaited_once_with("a/b", 12, force_refresh=True)
    catalogues = await tools["studio_lody_catalogues"].invoke({})

    assert repositories == {
        "result": "found",
        "workspaceId": "ws-1",
        "repositories": [],
    }, "Preserve UI payloads and add the application result."
    issue = typ.cast("dict[str, object]", detail["issue"])
    comments = typ.cast("list[dict[str, object]]", issue["comments"])
    comment = comments[0]
    assert comment["body"] == "Review", "Issue detail includes its comments."
    assert catalogues["machines"] == [], "Return Lody catalogue data unchanged."


@pytest.mark.asyncio
async def test_issues_forward_ui_filters_and_refresh() -> None:
    """Pass the UI's repository, search filters and refresh flag to Studio."""
    studio, tools = _build_tools()
    result = await tools["studio_issues"].invoke({
        "repo": "a/b",
        "label": "bug",
        "q": "cache",
        "refresh": True,
    })
    call = studio.get_issues.await_args.kwargs
    assert result["result"] == "found", "Keep the result separate from payload data."
    assert call["repository"] == "a/b", "Forward the selected repository."
    assert call["filters"] == IssueQueryFilters(label="bug", query="cache"), (
        "Forward both UI filter fields."
    )
    assert call["force_refresh"] is True, "Honour the requested refresh."


@pytest.mark.asyncio
async def test_roadmap_structured_fallback_and_visibility_results() -> None:
    """Roadmap data and absent visibility keep the UI's outcome semantics."""
    studio, tools = _build_tools()

    structured = await tools["studio_roadmap"].invoke({
        "repo": "a/b",
        "revision": "main",
    })
    studio.get_roadmap.return_value = RoadmapRead(
        "found", {"markdown": "# Fallback roadmap", "path": "roadmap.md"}
    )
    fallback = await tools["studio_roadmap"].invoke({"repo": "a/b"})
    studio.get_roadmap.return_value = RoadmapRead("unlinked")
    unlinked = await tools["studio_roadmap"].invoke({"repo": "secret/private"})
    plan = await tools["studio_plan"].invoke({"repo": "a/b", "plan": "2.1.1"})

    assert structured == {"result": "found", "export": {"phases": []}}, (
        "Preserve structured roadmap data."
    )
    assert fallback == {
        "result": "found",
        "markdown": "# Fallback roadmap",
        "path": "roadmap.md",
    }, "Preserve Markdown fallback fields."
    assert unlinked == {"result": "absent"}, "Do not reveal unlinked repository data."
    assert studio.get_roadmap.await_args.kwargs["revision"] is RoadmapRevision.HEAD, (
        "Default the roadmap revision exactly as the UI does."
    )
    plan_data = typ.cast("dict[str, object]", plan["plan"])
    assert plan_data["markdown"] == "# Plan", "Read ExecPlan data."


@pytest.mark.asyncio
async def test_step_excerpt_matches_selected_revision_and_preserves_visibility(
    snapshot: SnapshotAssertion,
) -> None:
    """Copy exact step source through the shared cached roadmap read."""
    studio, tools = _build_tools()
    source = "## 2. Delivery\nIntro\n### 2.1. Ship\n- [ ] 2.1.1 Do\n### 2.2. Later"
    studio.get_roadmap.return_value = RoadmapRead(
        "found",
        {
            "repository": "a/b",
            "workspaceId": "ws-1",
            "path": "docs/roadmap.md",
            "oid": "abc",
            "markdown": source,
        },
    )
    result = await tools["studio_step_excerpt"].invoke({
        "repo": "a/b",
        "phase": "2",
        "step": "2.1",
        "revision": "main",
    })
    assert {**result, "text": str(result["text"]).split("\n")} == snapshot, (
        "Review the exact selected source and revision."
    )
    assert "2.2. Later" not in str(result["text"]), "Exclude adjacent steps."
    studio.get_roadmap.assert_awaited_with(
        "a/b", refresh=False, revision=RoadmapRevision.MAIN
    )
    assert (
        await tools["studio_step_excerpt"].invoke({
            "repo": "a/b",
            "phase": "2",
            "step": "2.3",
        })
    ) == {"result": "absent"}, "Do not substitute a neighbouring step."
    studio.get_roadmap.return_value = RoadmapRead("unlinked")
    assert (
        await tools["studio_step_excerpt"].invoke({
            "repo": "a/b",
            "phase": "2",
            "step": "2.1",
        })
    ) == {"result": "absent"}, "Keep unlinked repositories hidden."


@pytest.mark.asyncio
async def test_invalid_selectors_and_provider_failures_are_safe() -> None:
    """Reject malformed selectors without exposing provider failure messages."""
    studio, tools = _build_tools()

    with pytest.raises(ToolError) as bad_plan:
        await tools["studio_plan"].invoke({"repo": "a/b", "plan": "private"})
    assert (bad_plan.value.status, bad_plan.value.message) == (
        HTTPStatus.BAD_REQUEST,
        "Invalid task number.",
    ), "Plan validation has the same safe message as the UI."
    studio.get_issues.side_effect = RuntimeError("secret provider response")
    with pytest.raises(ToolError) as failure:
        await tools["studio_issues"].invoke({"repo": "a/b"})
    assert (failure.value.status, failure.value.message) == (
        HTTPStatus.INTERNAL_SERVER_ERROR,
        "Studio read failed.",
    ), "Provider details must not reach the MCP caller."


@pytest.mark.asyncio
async def test_prompt_preview_save_workspace_and_revision_contract(
    tmp_path: pathlib.Path,
    preview_request: dict[str, object],
) -> None:
    """Prompt tools share rendering, workspace checks and conditional saves."""
    bank = BankFiles(tmp_path)
    _, tools = _build_tools(bank)

    initial = await tools["roadmap_prompt_bank"].invoke({"repo": "a/b"})
    preview = await tools["roadmap_prompt_preview"].invoke(preview_request)
    await _expect_tool_error(
        tools["roadmap_prompt_preview"],
        {**preview_request, "source": "{{"},
        HTTPStatus.BAD_REQUEST,
        "Check template syntax, variables and YAML types.",
    )
    save = {
        "repo": "a/b",
        "workspaceId": "ws-1",
        "type": "template",
        "revision": initial["revision"],
        "name": "Brief",
        "source": _TEMPLATE_SOURCE,
    }
    saved = await tools["roadmap_prompt_save"].invoke(save)
    assert preview["workspaceId"] == "ws-1", "Bind previews to this workspace."
    assert preview["prompt"] == "2.2.1\n", "Use the same task validation and renderer."
    saved_templates = typ.cast("dict[str, object]", saved["templates"])
    assert saved_templates["Brief"] == _TEMPLATE_SOURCE, (
        "Save a template through the shared revision-checked bank."
    )
    assert tools["roadmap_prompt_save"].writes, "Mark bank mutation in tool metadata."

    profile = await tools["roadmap_prompt_save"].invoke({
        "repo": "a/b",
        "workspaceId": "ws-1",
        "type": "project",
        "revision": saved["revision"],
        "template": "Brief",
        "references": None,
        "options": "focus: local",
    })
    assert profile["template"] == "Brief", "Save project profile selections too."
    await _expect_tool_error(
        tools["roadmap_prompt_save"],
        {**save, "workspaceId": "ws-2"},
        HTTPStatus.FORBIDDEN,
        "Workspace does not match this tool.",
    )
    await _expect_tool_error(
        tools["roadmap_prompt_save"],
        save,
        HTTPStatus.CONFLICT,
        "Settings changed. Copy unsaved edits, then reload before saving.",
    )
    assert read_bank(bank, "a/b")["template"] == "Brief", (
        "The stale write must not change the saved profile."
    )
    await _expect_tool_error(
        _build_tools()[1]["roadmap_prompt_bank"],
        {"repo": "a/b"},
        HTTPStatus.INTERNAL_SERVER_ERROR,
        "Cannot access roadmap settings.",
    )
    await _expect_tool_error(
        tools["roadmap_prompt_preview"],
        {**preview_request, "source": "x" * 524288},
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        "Prompt request exceeds 512 KiB.",
    )


@pytest.mark.asyncio
async def test_mcp_renders_full_step_with_the_shared_template_rules(
    preview_request: dict[str, object],
) -> None:
    """Step previews remain read-only and use the same renderer as Falcon."""
    _, tools = _build_tools()
    task = preview_request.pop("task")
    preview_request["step"] = {
        "number": "2.2",
        "title": "Release",
        "question": None,
        "phaseNumber": "2",
        "phaseTitle": "Delivery",
        "markdown": "## 2. Delivery\n### 2.2. Release\n- [ ] 2.2.1. Write the preview.",
        "path": "docs/roadmap.md",
        "tasks": [task],
    }
    preview_request["source"] = "{% for item in tasks %}{{ item.number }}{% endfor %}"
    result = await tools["roadmap_prompt_preview"].invoke(preview_request)
    assert result["prompt"] == "2.2.1\n", "Iterate step tasks."
    assert result["branch"] == "2-2-release", "Use the step branch."
    assert tools["roadmap_prompt_preview"].writes is False, "Preview is read-only."
