"""Render a copy-only Lody command from validated Studio controls."""

import dataclasses as dc
import json
import re

from ishiban.mcp_composer_support import (
    boolean_value,
    invalid_request_error,
    object_fields,
    optional_string,
    string_list,
    string_value,
)

_COMMAND_FIELDS = {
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
    "mcpServers",
}


@dc.dataclass(frozen=True, slots=True)
class _WorkContext:
    """Validated branch, project and repository for one new session."""

    repository: str
    project: dict[str, object] | None
    use_worktree: bool
    branch: str | None


def _shell_quote(value: str) -> str:
    """Quote one literal POSIX shell argument, including apostrophes.

    Returns
    -------
    str
        One shell word that restores the original argument.

    """
    if "\0" in value:
        invalid_request_error("shell argument", "cannot contain NUL.")
    return "'" + value.replace("'", "'\\''") + "'"


def _prompt_delimiter(prompt: str) -> str:
    """Choose a heredoc marker absent from every prompt line.

    Returns
    -------
    str
        The first available ``ISHIBAN_PROMPT`` marker.
    """
    lines = set(re.split(r"\r?\n", prompt))
    delimiter = "ISHIBAN_PROMPT"
    index = 1
    while delimiter in lines:
        delimiter = f"ISHIBAN_PROMPT_{index}"
        index += 1
    return delimiter


def _push_flag(parts: list[str], name: str, value: str | None) -> None:
    """Append a quoted option only when its value is non-empty."""
    if value:
        parts.extend((f"--{name}", _shell_quote(value)))


def _project(value: object) -> dict[str, object] | None:
    """Validate the catalogue project fields used by the command preview.

    Returns
    -------
    dict[str, object] or None
        The validated project, or ``None`` when no project was selected.

    """
    if value is None:
        return None
    project = object_fields(
        value,
        name="project",
        allowed={"projectId", "name", "kind", "repoFullName", "localPath"},
        required={"projectId", "name", "kind", "repoFullName", "localPath"},
    )
    for key in ("projectId", "name", "kind"):
        string_value(project[key], name=f"project.{key}")
    if project["kind"] == "local" and not str(project["projectId"]).strip():
        invalid_request_error("project.projectId", "cannot be blank.")
    for key in ("repoFullName", "localPath"):
        if project[key] is not None:
            string_value(project[key], name=f"project.{key}")
    return project


def _push_agent(parts: list[str], frame: dict[str, object]) -> None:
    """Append the selected role or machine/config/model set."""
    role = optional_string(frame, "agentRole")
    if role:
        _push_flag(parts, "agent-role", role)
        return
    for key, option in (
        ("machine", "machine"),
        ("agentConfig", "agent-config"),
        ("model", "model"),
    ):
        _push_flag(parts, option, optional_string(frame, key))


def _push_work_context(parts: list[str], context: _WorkContext) -> None:
    """Append local project or GitHub repository context and its branch."""
    if context.project is not None and context.project["kind"] == "local":
        project_id = string_value(
            context.project["projectId"], name="project.projectId"
        )
        _push_flag(parts, "local-project", project_id)
        if context.use_worktree:
            parts.append("--worktree")
    elif context.repository.strip():
        _push_flag(parts, "repo", context.repository)
    else:
        invalid_request_error("repository", "cannot be blank.")
    _push_flag(parts, "branch", context.branch)


def _push_mcp_servers(parts: list[str], frame: dict[str, object]) -> None:
    """Append selected MCP server IDs as compact JSON inside one quoted word."""
    if "mcpServers" not in frame:
        return
    servers = string_list(frame["mcpServers"], name="mcpServers")
    if servers:
        encoded = json.dumps(servers, ensure_ascii=False, separators=(",", ":"))
        _push_flag(parts, "mcp-server-ids", encoded)


def _command_string(frame: dict[str, object], parent: str | None) -> str:
    """Render a Lody create command without executing it.

    Returns
    -------
    str
        Shell command text for operator review.

    """
    workspace = string_value(frame["workspaceSlug"], name="workspaceSlug")
    repository = string_value(frame["repository"], name="repository")
    prompt = string_value(frame["prompt"], name="prompt")
    parts = ["lody session create"]
    if not workspace.strip():
        invalid_request_error("workspaceSlug", "cannot be blank.")
    _push_flag(parts, "workspace", workspace)
    _push_agent(parts, frame)
    project = _project(frame.get("project"))
    use_worktree = boolean_value(frame.get("useWorktree", False), name="useWorktree")
    if not parent:
        _push_work_context(
            parts,
            _WorkContext(
                repository=repository,
                project=project,
                use_worktree=use_worktree,
                branch=optional_string(frame, "branch"),
            ),
        )
    _push_flag(parts, "title", optional_string(frame, "title"))
    _push_flag(parts, "parent", parent)
    _push_mcp_servers(parts, frame)
    delimiter = _prompt_delimiter(prompt)
    return (
        f"{' '.join(parts)} --prompt-file - --json <<'{delimiter}'\n"
        f"{prompt}\n{delimiter}"
    )


def render_lody_command(
    arguments: dict[str, object], *, trusted_parent_external_id: str | None = None
) -> str:
    """Return shell-safe command text for a validated parent identity.

    ``parentSessionId`` is a durable public ID and is never a Lody CLI value.
    The transport may pass the corresponding external ID through the explicit
    ``trusted_parent_external_id`` argument after checking workspace ownership.

    Example
    -------
    ``render_lody_command({...}, trusted_parent_external_id="lody-7")``
    returns a command with ``--parent 'lody-7'`` and no repository flags.

    Returns
    -------
    str
        A copyable command preview. The command is not executed.

    """
    frame = object_fields(
        arguments,
        name="Lody command input",
        allowed=_COMMAND_FIELDS,
        required={"workspaceSlug", "repository", "prompt"},
    )
    if "parentSessionId" in frame:
        invalid_request_error(
            "parentSessionId", "must be resolved by the transport first."
        )
    if trusted_parent_external_id is not None:
        trusted_parent_external_id = string_value(
            trusted_parent_external_id, name="trusted parent external ID"
        )
        if not trusted_parent_external_id:
            invalid_request_error("trusted parent external ID", "cannot be empty.")
    return _command_string(frame, trusted_parent_external_id)
