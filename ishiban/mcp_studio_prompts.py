"""Publish prompt-bank read, preview and save operations over MCP."""

import asyncio
import collections.abc as cabc
import typing as typ
from http import HTTPStatus

import msgspec
import yaml
from jinja2 import TemplateError

from ishiban.mcp_contract import Tool, ToolError
from ishiban.mcp_studio_inputs import required_string
from ishiban.mcp_studio_schemas import (
    PROMPT_PREVIEW_SCHEMA,
    PROMPT_SAVE_SCHEMA,
    ROADMAP_PROMPT_BANK_SCHEMA,
)
from ishiban.roadmap_bank import StaleBankError
from ishiban.roadmap_prompt_service import RoadmapPromptService

if typ.TYPE_CHECKING:
    from ishiban.roadmap_bank import BankStore

type PromptAction = cabc.Callable[..., dict[str, object]]

_MAX_BODY_BYTES = 524288


def prompt_tools(bank: BankStore | None, workspace_id: str) -> list[Tool]:
    """Build local prompt-bank tools bound to one workspace.

    Returns
    -------
    list[Tool]
        The read, preview and conditional save operations.
    """
    prompts = RoadmapPromptService(bank, workspace_id)
    return [
        Tool(
            "roadmap_prompt_bank",
            "Read local prompt templates and a repository profile.",
            ROADMAP_PROMPT_BANK_SCHEMA,
            lambda args: _read(prompts, args),
        ),
        Tool(
            "roadmap_prompt_preview",
            "Render a prompt preview from validated task facts without saving it.",
            PROMPT_PREVIEW_SCHEMA,
            lambda args: _preview(prompts, args),
        ),
        Tool(
            "roadmap_prompt_save",
            "Save a template or project profile using the latest bank revision.",
            PROMPT_SAVE_SCHEMA,
            lambda args: _save(prompts, workspace_id, args),
            writes=True,
        ),
    ]


async def _read(
    prompts: RoadmapPromptService, args: dict[str, object]
) -> dict[str, object]:
    """Read one repository's local prompt bank off the MCP event loop.

    Returns
    -------
    dict
        Bank projection with workspace identity.
    """
    repository = required_string(args, "repo")
    return await asyncio.to_thread(_prompt_call, prompts.read, repository)


async def _preview(
    prompts: RoadmapPromptService, args: dict[str, object]
) -> dict[str, object]:
    """Render a validated preview without loading or writing the bank.

    Returns
    -------
    dict
        Rendered prompt and branch with workspace identity.
    """
    repository = required_string(args, "repo")
    body = _prompt_body(args, excluded={"repo"})
    return await asyncio.to_thread(_prompt_call, prompts.preview, repository, body)


async def _save(
    prompts: RoadmapPromptService,
    workspace_id: str,
    args: dict[str, object],
) -> dict[str, object]:
    """Check workspace identity before a revision-conditional local write.

    Returns
    -------
    dict
        Saved bank projection with workspace identity.

    Raises
    ------
    ToolError
        If workspace identity does not match the bound service.
    """
    supplied_workspace = required_string(args, "workspaceId")
    if supplied_workspace != workspace_id:
        raise ToolError(HTTPStatus.FORBIDDEN, "Workspace does not match this tool.")
    repository = required_string(args, "repo")
    body = _prompt_body(args, excluded={"repo", "workspaceId"})
    return await asyncio.to_thread(_prompt_call, prompts.save, repository, body)


def _prompt_call(action: PromptAction, *args: object) -> dict[str, object]:
    """Translate local prompt-bank errors to stable safe status and messages.

    Returns
    -------
    dict
        The application use case's prompt-bank result.
    """
    try:
        return action(*args)
    except (
        StaleBankError,
        OSError,
        yaml.YAMLError,
        TemplateError,
        ValueError,
        TypeError,
        RecursionError,
        OverflowError,
    ) as error:
        _raise_prompt_error(error)


def _raise_prompt_error(error: Exception) -> typ.NoReturn:
    """Raise a safe prompt error while retaining the HTTP route semantics.

    Raises
    ------
    ToolError
        Always, with a stable status and client-safe message.
    """
    match error:
        case ToolError():
            raise error
        case StaleBankError():
            raise ToolError(
                HTTPStatus.CONFLICT,
                "Settings changed. Copy unsaved edits, then reload before saving.",
            ) from error
        case (
            yaml.YAMLError()
            | TemplateError()
            | ValueError()
            | TypeError()
            | RecursionError()
            | OverflowError()
        ):
            message = (
                str(error)
                if type(error) is ValueError
                else "Check template syntax, variables and YAML types."
            )
            raise ToolError(HTTPStatus.BAD_REQUEST, message) from error
        case _:
            raise ToolError(
                HTTPStatus.INTERNAL_SERVER_ERROR, "Cannot access roadmap settings."
            ) from error


def _prompt_body(args: dict[str, object], *, excluded: set[str]) -> bytes:
    """Encode prompt JSON under the HTTP route's request-size bound.

    Returns
    -------
    bytes
        JSON for the same prompt document accepted by the HTTP route.

    Raises
    ------
    ToolError
        If the encoded request exceeds 512 KiB.
    """
    body = {name: value for name, value in args.items() if name not in excluded}
    encoded = msgspec.json.encode(body)
    if len(encoded) > _MAX_BODY_BYTES:
        raise ToolError(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            "Prompt request exceeds 512 KiB.",
        )
    return encoded
