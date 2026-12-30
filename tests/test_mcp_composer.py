"""Check MCP composers against the Studio's stable prompt and command text."""

import copy
import typing as typ

import pytest

from ishiban.mcp_composer import COMPOSERS, compose_issue_prompt
from ishiban.mcp_composer_support import InvalidRequestError

_ISSUE: dict[str, object] = {
    "repository": "leynos/ishiban",
    "issueNumber": 120,
    "title": "Add MCP composer tools",
    "url": "https://github.com/leynos/ishiban/issues/120",
    "labels": ["feature"],
    "bodyMarkdown": "Support tool composition.",
    "coderabbitPromptMarkdown": None,
    "roadmapAnchors": ["2.4.1"],
}
_ISSUE_INPUT: dict[str, object] = {
    "issues": [_ISSUE],
    "recipeId": "execplan",
    "selectedSkills": ["rust-router", "hexagonal-architecture"],
    "includeCoderabbitPrompt": True,
    "includePostInstructions": True,
    "includeRoadmapAnchors": True,
}


def _invoke(name: str, arguments: dict[str, object]) -> dict[str, object]:
    """Call one registered handler through the public composer table.

    Returns
    -------
    dict[str, object]
        The handler's result frame.
    """
    return COMPOSERS[name][2](arguments)


def _assert_in_order(text: str, fragments: tuple[str, ...]) -> None:
    """Check UI section and command argument order against the rendered text."""
    offset = 0
    for fragment in fragments:
        position = text.find(fragment, offset)
        assert position >= 0, f"Missing or misplaced fragment {fragment!r}."
        offset = position + len(fragment)


def test_issue_prompt_matches_the_studio_fixture() -> None:
    """Keep prompt sections, branch suggestion and references in UI order."""
    result = compose_issue_prompt(_ISSUE_INPUT)
    prompt = typ.cast("str", result["prompt"])
    sections = (
        (
            "Please load the codegraph-mcp, rust-router and "
            "hexagonal-architecture skills."
        ),
        "Write an ExecPlan with observable milestones.",
        "Repository: leynos/ishiban\nBranch: issue-120-add-mcp-composer-tools",
        "## #120 Add MCP composer tools",
        "https://github.com/leynos/ishiban/issues/120",
        "Support tool composition.",
        "Roadmap: 2.4.1",
    )
    _assert_in_order(prompt, sections)
    assert prompt.endswith(
        "Include these references in the PR description:\nCloses #120"
    ), "Finish with the instructions and closing reference."
    characters = typ.cast("int", result["characters"])
    assert characters == len(prompt), (
        "Metrics count the same UTF-16 units as the browser for this fixture."
    )
    assert result["estimatedTokens"] == (characters + 3) // 4, (
        "Use the Studio's rough one-token-per-four-character estimate."
    )


def test_issue_prompt_handles_skill_deduplication_recipe_and_branch_choices() -> None:
    """Preserve codegraph deduplication, spike wording and parent branch omission."""
    arguments = {
        **_ISSUE_INPUT,
        "recipeId": "spike",
        "selectedSkills": ["codegraph-mcp", "python-router", "python-router"],
        "includePostInstructions": True,
        "includeRoadmapAnchors": False,
        "branch": None,
    }
    prompt = _invoke("studio.compose_issue_prompt", arguments)["prompt"]
    assert isinstance(prompt, str), "The handler returns Markdown text."
    assert prompt.startswith(
        "Please load the codegraph-mcp and python-router skills.\n\n"
        "Investigate the requirements, compare feasible designs and report risks, "
        "evidence and a recommendation. Leave production code unchanged.\n\n"
        "Repository: leynos/ishiban\n\n"
    ), "A parent-supplied branch is absent from the prompt."
    assert "Roadmap:" not in prompt, "Disabled roadmap anchors are omitted."
    assert "Closes #120" not in prompt, "Spike prompts omit PR closing instructions."


def test_issue_prompt_uses_cleaned_plan_and_utf16_metrics() -> None:
    """Prefer server-cleaned Markdown and count supplementary characters like JS."""
    issue = {
        **_ISSUE,
        "bodyMarkdown": "Brief.\n\n**💡 User Tips**\nDiscard this block.",
        "coderabbitPromptMarkdown": "Plan from CodeRabbit.",
        "promptMarkdown": "Cleaned 🧪 plan.",
    }
    result = compose_issue_prompt({
        **_ISSUE_INPUT,
        "issues": [issue],
        "selectedSkills": [],
        "includeCoderabbitPrompt": True,
        "includePostInstructions": False,
        "includeRoadmapAnchors": False,
    })
    prompt = typ.cast("str", result["prompt"])
    assert "Cleaned 🧪 plan." in prompt, "Server cleanup takes precedence."
    assert "Discard this block." not in prompt, "Unused source tips stay out."
    assert result["characters"] == len(prompt.encode("utf-16-le")) // 2, (
        "Supplementary Unicode uses JavaScript string length semantics."
    )


@pytest.mark.parametrize(
    "change",
    [
        {"recipeId": "unknown"},
        {"includePostInstructions": 1},
        {"unexpected": "value"},
        {"branch": 9},
        {"issues": [{**_ISSUE, "issueNumber": True}]},
        {"issues": [_ISSUE, {**_ISSUE, "repository": "leynos/another"}]},
        {"issues": [{**_ISSUE, "promptMarkdown": None}]},
    ],
)
def test_issue_prompt_rejects_invalid_requests(change: dict[str, object]) -> None:
    """Raise ValueError when direct callers bypass JSON Schema validation."""
    with pytest.raises(InvalidRequestError):
        compose_issue_prompt({**_ISSUE_INPUT, **change})


def test_roadmap_prompt_uses_the_existing_renderer() -> None:
    """Render the same task facts and branch as the Roadmap prompt page."""
    result = _invoke(
        "studio.compose_roadmap_prompt",
        {
            "repository": "Leynos/Ishiban",
            "source": "{{ task.number }} | {{ task.title }}",
            "options": "",
            "references": None,
            "task": {
                "number": "2.1.2",
                "text": "Implement MCP composer functions",
                "block": "- [ ] 2.1.2. Implement MCP composer functions",
                "checked": False,
                "path": "docs/roadmap.md",
                "sections": [],
            },
        },
    )
    assert result == {
        "prompt": "2.1.2 | Implement MCP composer functions\n",
        "branch": "2-1-2-mcp-composer-functions",
    }, "Use the shared roadmap prompt domain, including normalized repository names."


def test_roadmap_prompt_rejects_invalid_preview_data() -> None:
    """Reject unknown fields and malformed task facts before rendering."""
    arguments: dict[str, object] = {
        "repository": "leynos/ishiban",
        "source": "{{ task.number }}",
        "options": "",
        "references": None,
        "task": {
            "number": "2.x",
            "text": "Bad anchor",
            "block": "- [ ] 2.x Bad anchor",
            "checked": False,
            "path": "docs/roadmap.md",
            "sections": [],
        },
    }
    with pytest.raises(ValueError, match="Invalid task number"):
        _invoke("studio.compose_roadmap_prompt", arguments)
    with pytest.raises(InvalidRequestError, match="unsupported fields"):
        _invoke("studio.compose_roadmap_prompt", {**arguments, "extra": True})


def test_command_matches_the_studio_fixture_and_quotes_every_argument() -> None:
    """Render local project flags and keep prompt text literal in a heredoc."""
    result = _invoke(
        "studio.render_lody_command",
        {
            "workspaceSlug": "leynos",
            "repository": "leynos/ishiban",
            "prompt": "Ship O'Neil's patch.",
            "machine": "desk 1",
            "agentConfig": "codex-default",
            "model": "gpt-6",
            "project": {
                "projectId": "p'1",
                "name": "Ishiban",
                "kind": "local",
                "repoFullName": "leynos/ishiban",
                "localPath": "/srv/ishiban",
            },
            "useWorktree": True,
            "branch": "feature/issue-120",
            "title": "MCP composer",
            "mcpServers": ["docs", "search"],
        },
    )
    command = typ.cast("str", result["command"])
    options = (
        "lody session create --workspace 'leynos'",
        "--machine 'desk 1' --agent-config 'codex-default' --model 'gpt-6'",
        "--local-project 'p'\\''1' --worktree",
        "--branch 'feature/issue-120' --title 'MCP composer'",
        '--mcp-server-ids \'["docs","search"]\'',
    )
    _assert_in_order(command, options)
    assert command.endswith(
        "--prompt-file - --json <<'ISHIBAN_PROMPT'\n"
        "Ship O'Neil's patch.\nISHIBAN_PROMPT"
    ), "Send the literal prompt through a closed heredoc."


def test_command_parent_is_transport_bound_and_removes_work_context() -> None:
    """Only a trusted external parent ID reaches Lody's command line."""
    command = _invoke(
        "studio.render_lody_command",
        {
            "workspaceSlug": "leynos",
            "repository": "leynos/ishiban",
            "prompt": "Continue.",
            "title": "Child",
            "parentExternalId": "lody-parent-1",
            "branch": "ignored-branch",
            "project": {
                "projectId": "p1",
                "name": "Ishiban",
                "kind": "local",
                "repoFullName": "leynos/ishiban",
                "localPath": "/srv/ishiban",
            },
            "useWorktree": True,
        },
    )["command"]
    assert command == (
        "lody session create --workspace 'leynos' --title 'Child' "
        "--parent 'lody-parent-1' --prompt-file - --json <<'ISHIBAN_PROMPT'\n"
        "Continue.\nISHIBAN_PROMPT"
    ), "A parent session replaces repository, project, worktree and branch flags."
    with pytest.raises(ValueError, match="must be replaced"):
        _invoke(
            "studio.render_lody_command",
            {
                "workspaceSlug": "leynos",
                "repository": "leynos/ishiban",
                "prompt": "Continue.",
                "parentSessionId": "durable-public-id",
            },
        )


def test_command_delimiter_skips_prompt_collisions_and_role_takes_precedence() -> None:
    """Avoid a heredoc collision and follow the UI's role-over-machine rule."""
    result = _invoke(
        "studio.render_lody_command",
        {
            "workspaceSlug": "leynos",
            "repository": "leynos/ishiban",
            "prompt": "ISHIBAN_PROMPT\nISHIBAN_PROMPT_1",
            "agentRole": "reviewer",
            "machine": "unused",
            "agentConfig": "unused",
            "model": "unused",
        },
    )
    command = typ.cast("str", result["command"])
    assert "--agent-role 'reviewer'" in command, "The role is passed exactly."
    assert "--machine" not in command, "Role selection suppresses machine options."
    assert "--agent-config" not in command, "Role selection suppresses config options."
    assert "<<'ISHIBAN_PROMPT_2'" in command, "Choose a free heredoc marker."
    assert command.endswith("\nISHIBAN_PROMPT_2"), "Close the chosen heredoc."


def test_composer_schemas_are_closed_and_hide_external_parent_ids() -> None:
    """Keep the public command schema closed and accept only durable parent IDs."""
    for _description, schema, _handler in COMPOSERS.values():
        assert schema["additionalProperties"] is False, "Tool objects are closed."
    command_schema = COMPOSERS["studio.render_lody_command"][1]
    properties = typ.cast("dict[str, object]", command_schema["properties"])
    assert "parentSessionId" in properties, "Callers select a durable public ID."
    assert "parentExternalId" not in properties, "External IDs stay internal."


def test_composer_renders_the_same_full_step_facts_as_prompt_preview() -> None:
    """The pure MCP composer accepts a step without inventing one task."""
    step = {
        "number": "2.2",
        "title": "Release",
        "question": None,
        "phaseNumber": "2",
        "phaseTitle": "Delivery",
        "markdown": "## 2. Delivery\n### 2.2. Release",
        "path": "docs/roadmap.md",
        "tasks": [],
    }
    result = _invoke(
        "studio.compose_roadmap_prompt",
        {
            "repository": "team/project",
            "source": "{{ step.number }}: {{ roadmap_excerpt }}",
            "options": "",
            "references": None,
            "step": step,
        },
    )
    assert result["prompt"] == "2.2: ## 2. Delivery\n### 2.2. Release\n", (
        "Expose the full step source."
    )
    assert result["branch"] == "2-2-release", "Use the step branch."


def test_composer_handlers_reject_non_object_arguments() -> None:
    """Raise ValueError for values that cannot be MCP argument objects."""
    with pytest.raises(InvalidRequestError, match="must be an object"):
        compose_issue_prompt(typ.cast("dict[str, object]", ["bad"]))


def test_schema_copy_does_not_mutate_shared_issue_fixture() -> None:
    """Keep nested test inputs independent from handler behaviour."""
    original = copy.deepcopy(_ISSUE)
    compose_issue_prompt(_ISSUE_INPUT)
    assert original == _ISSUE, "Composition does not mutate caller-owned input."


@pytest.mark.parametrize("field", ["workspaceSlug", "repository"])
@pytest.mark.parametrize("empty", ["", "   "])
def test_command_requires_context(field: str, empty: str) -> None:
    """Never let the CLI silently select a workspace or repository."""
    frame = {"workspaceSlug": "team", "repository": "team/tool", "prompt": "Work"}
    with pytest.raises(InvalidRequestError):
        _invoke("studio.render_lody_command", {**frame, field: empty})


def test_same_repository_bundle() -> None:
    """Retain both issues in the prompt and the closing instructions."""
    second = {
        **_ISSUE,
        "issueNumber": 121,
        "title": "Test composition",
        "url": "https://github.com/leynos/ishiban/issues/121",
    }
    result = compose_issue_prompt({**_ISSUE_INPUT, "issues": [_ISSUE, second]})
    _assert_in_order(
        str(result["prompt"]),
        (
            "## #120 Add MCP composer tools",
            "## #121 Test composition",
            "Closes #120",
            "Closes #121",
        ),
    )


@pytest.mark.parametrize("identifier", ["", "   "])
def test_local_project_needs_an_identifier(identifier: str) -> None:
    """Reject blank identifiers even with a valid repository fallback."""
    project = {
        "projectId": identifier,
        "name": "Example",
        "kind": "local",
        "repoFullName": None,
        "localPath": "/srv/example",
    }
    with pytest.raises(InvalidRequestError, match="projectId"):
        _invoke(
            "studio.render_lody_command",
            {
                "workspaceSlug": "team",
                "repository": "team/tool",
                "prompt": "Work",
                "project": project,
            },
        )
