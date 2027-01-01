"""Closed JSON schemas for the Studio and roadmap prompt MCP tools."""

_STRING = {"type": "string", "minLength": 1}
_BOOLEAN = {"type": "boolean"}

STUDIO_REPOSITORIES_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"refresh": _BOOLEAN},
    "additionalProperties": False,
}
STUDIO_ISSUES_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "repo": _STRING,
        "label": {"type": "string"},
        "q": {"type": "string"},
        "refresh": _BOOLEAN,
    },
    "additionalProperties": False,
}
STUDIO_ISSUE_DETAIL_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "repo": _STRING,
        "number": {"type": "integer", "minimum": 1},
        "refresh": _BOOLEAN,
    },
    "required": ["repo", "number"],
    "additionalProperties": False,
}
STUDIO_OPEN_PULL_REQUESTS_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"repo": _STRING, "refresh": _BOOLEAN},
    "required": ["repo"],
    "additionalProperties": False,
}
STUDIO_LODY_CATALOGUES_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"refresh": _BOOLEAN},
    "additionalProperties": False,
}
STUDIO_ROADMAP_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "repo": _STRING,
        "revision": {"type": "string", "enum": ["head", "main", "release"]},
        "refresh": _BOOLEAN,
    },
    "required": ["repo"],
    "additionalProperties": False,
}
STUDIO_STEP_EXCERPT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "repo": _STRING,
        "phase": _STRING,
        "step": _STRING,
        "revision": {"type": "string", "enum": ["head", "main", "release"]},
    },
    "required": ["repo", "phase", "step"],
    "additionalProperties": False,
}
STUDIO_PLAN_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"repo": _STRING, "plan": _STRING},
    "required": ["repo", "plan"],
    "additionalProperties": False,
}
ROADMAP_PROMPT_BANK_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"repo": _STRING},
    "required": ["repo"],
    "additionalProperties": False,
}

_SECTION = {
    "type": "object",
    "properties": {
        "number": _STRING,
        "title": _STRING,
        "heading": _STRING,
        "intro": {"type": "string"},
        "level": {"type": "integer"},
    },
    "required": ["number", "title", "heading", "intro", "level"],
    "additionalProperties": False,
}
_TASK = {
    "type": "object",
    "properties": {
        "number": _STRING,
        "text": {"type": "string"},
        "block": {"type": "string"},
        "checked": _BOOLEAN,
        "path": {"type": "string"},
        "sections": {"type": "array", "items": _SECTION},
    },
    "required": ["number", "text", "block", "checked", "path", "sections"],
    "additionalProperties": False,
}
STEP_PROMPT_SCHEMA = {
    "type": "object",
    "properties": {
        "number": _STRING,
        "title": _STRING,
        "question": {"type": ["string", "null"]},
        "phaseNumber": _STRING,
        "phaseTitle": _STRING,
        "markdown": {"type": "string"},
        "path": _STRING,
        "tasks": {"type": "array", "items": _TASK, "maxItems": 256},
    },
    "required": [
        "number",
        "title",
        "question",
        "phaseNumber",
        "phaseTitle",
        "markdown",
        "path",
        "tasks",
    ],
    "additionalProperties": False,
}
_REFERENCES = {
    "anyOf": [
        {"type": "array", "items": {"type": "string"}},
        {"type": "null"},
    ]
}

PROMPT_PREVIEW_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "repo": _STRING,
        "source": {"type": "string"},
        "options": {"type": "string"},
        "references": _REFERENCES,
        "task": _TASK,
        "step": STEP_PROMPT_SCHEMA,
        "template": {"type": "string"},
        "branch": {"type": "string"},
    },
    "required": ["repo", "source", "options", "references"],
    "oneOf": [{"required": ["task"]}, {"required": ["step"]}],
    "additionalProperties": False,
}
PROMPT_SAVE_SCHEMA: dict[str, object] = {
    "type": "object",
    "oneOf": [
        {
            "type": "object",
            "properties": {
                "repo": _STRING,
                "workspaceId": _STRING,
                "type": {"const": "template"},
                "revision": _STRING,
                "name": _STRING,
                "source": {"type": "string"},
            },
            "required": ["repo", "workspaceId", "type", "revision", "name", "source"],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {
                "repo": _STRING,
                "workspaceId": _STRING,
                "type": {"const": "project"},
                "revision": _STRING,
                "template": _STRING,
                "references": _REFERENCES,
                "options": {"type": "string"},
            },
            "required": [
                "repo",
                "workspaceId",
                "type",
                "revision",
                "template",
                "references",
                "options",
            ],
            "additionalProperties": False,
        },
    ],
}
