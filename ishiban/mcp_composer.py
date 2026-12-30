"""Publish closed schemas for the Studio's pure MCP composer tools."""

import collections.abc as cabc

from ishiban.mcp_composer_command import render_lody_command
from ishiban.mcp_composer_prompts import compose_issue_prompt
from ishiban.mcp_composer_roadmap import compose_roadmap_prompt
from ishiban.mcp_composer_support import (
    invalid_request_error,
    object_fields,
    optional_string,
)
from ishiban.mcp_studio_schemas import STEP_PROMPT_SCHEMA

type Handler = cabc.Callable[[dict[str, object]], dict[str, object]]
type ToolContract = tuple[str, dict[str, object], Handler]

_STRING: dict[str, object] = {"type": "string"}
_STRING_ARRAY: dict[str, object] = {"type": "array", "items": _STRING}
_ISSUE: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "repository",
        "issueNumber",
        "title",
        "url",
        "labels",
        "bodyMarkdown",
        "coderabbitPromptMarkdown",
        "roadmapAnchors",
    ],
    "properties": {
        "repository": _STRING,
        "issueNumber": {"type": "integer", "minimum": 1},
        "title": _STRING,
        "url": _STRING,
        "labels": _STRING_ARRAY,
        "bodyMarkdown": _STRING,
        "promptMarkdown": _STRING,
        "coderabbitPromptMarkdown": {"type": ["string", "null"]},
        "roadmapAnchors": _STRING_ARRAY,
    },
}
_SECTION: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["number", "title", "heading", "intro", "level"],
    "properties": {
        "number": _STRING,
        "title": _STRING,
        "heading": _STRING,
        "intro": _STRING,
        "level": {"type": "integer"},
    },
}
_TASK: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["number", "text", "block", "checked", "path", "sections"],
    "properties": {
        "number": _STRING,
        "text": _STRING,
        "block": _STRING,
        "checked": {"type": "boolean"},
        "path": _STRING,
        "sections": {"type": "array", "items": _SECTION},
    },
}
_PROJECT: dict[str, object] = {
    "type": ["object", "null"],
    "additionalProperties": False,
    "required": ["projectId", "name", "kind", "repoFullName", "localPath"],
    "properties": {
        "projectId": _STRING,
        "name": _STRING,
        "kind": _STRING,
        "repoFullName": {"type": ["string", "null"]},
        "localPath": {"type": ["string", "null"]},
    },
}


def _render_command_tool(arguments: dict[str, object]) -> dict[str, object]:
    """Pass a transport-validated parent identity to the command renderer.

    Returns
    -------
    dict[str, object]
        The copy-only shell command under ``command``.

    """
    allowed = {
        "workspaceSlug",
        "repository",
        "prompt",
        "agentRole",
        "machine",
        "agentConfig",
        "model",
        "project",
        "useWorktree",
        "branch",
        "title",
        "parentSessionId",
        "parentExternalId",
        "mcpServers",
    }
    frame = object_fields(
        arguments,
        name="Lody command input",
        allowed=allowed,
        required={"workspaceSlug", "repository", "prompt"},
    )
    if "parentSessionId" in frame:
        invalid_request_error(
            "parentSessionId", "must be replaced after transport validation."
        )
    trusted_parent = optional_string(frame, "parentExternalId")
    values = {key: value for key, value in frame.items() if key != "parentExternalId"}
    return {
        "command": render_lody_command(
            values, trusted_parent_external_id=trusted_parent
        )
    }


COMPOSERS: dict[str, ToolContract] = {
    "studio.compose_issue_prompt": (
        "Compose issue Markdown with the Studio recipe, skills and selected context.",
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["issues"],
            "properties": {
                "issues": {"type": "array", "items": _ISSUE},
                "recipeId": {
                    "type": "string",
                    "enum": ["execplan", "tdd", "stacked", "spike", "codex"],
                },
                "selectedSkills": _STRING_ARRAY,
                "includeCoderabbitPrompt": {"type": "boolean"},
                "includePostInstructions": {"type": "boolean"},
                "includeRoadmapAnchors": {"type": "boolean"},
                "branch": {"type": ["string", "null"]},
                "verb": {"enum": ["design", "implement"]},
                "execPlan": {"type": "boolean"},
                "shouldContinue": {"type": "boolean"},
                "basePr": {
                    "type": ["object", "null"],
                    "additionalProperties": False,
                    "required": ["repository", "number", "title", "headRef", "state"],
                    "properties": {
                        "repository": _STRING,
                        "number": {"type": "integer", "minimum": 1},
                        "title": _STRING,
                        "headRef": _STRING,
                        "state": {"enum": ["open", "closed"]},
                    },
                },
            },
        },
        compose_issue_prompt,
    ),
    "studio.compose_roadmap_prompt": (
        "Render a roadmap task or step prompt with the shared local template rules.",
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["repository", "source", "options", "references"],
            "oneOf": [{"required": ["task"]}, {"required": ["step"]}],
            "properties": {
                "repository": _STRING,
                "source": _STRING,
                "options": _STRING,
                "references": {"type": ["array", "null"], "items": _STRING},
                "task": _TASK,
                "step": STEP_PROMPT_SCHEMA,
                "template": _STRING,
                "branch": _STRING,
            },
        },
        compose_roadmap_prompt,
    ),
    "studio.render_lody_command": (
        "Render a quoted Lody session command for review; this tool never runs it.",
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["workspaceSlug", "repository", "prompt"],
            "properties": {
                "workspaceSlug": _STRING,
                "repository": _STRING,
                "prompt": _STRING,
                "agentRole": _STRING,
                "machine": _STRING,
                "agentConfig": _STRING,
                "model": _STRING,
                "project": _PROJECT,
                "useWorktree": {"type": "boolean"},
                "branch": _STRING,
                "title": _STRING,
                "parentSessionId": _STRING,
                "mcpServers": _STRING_ARRAY,
            },
        },
        _render_command_tool,
    ),
}
