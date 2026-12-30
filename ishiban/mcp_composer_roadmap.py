"""Render a supplied roadmap preview through the pure roadmap domain."""

import msgspec

from ishiban import roadmap_render
from ishiban.mcp_composer_support import (
    invalid_request_error,
    object_fields,
    string_value,
)
from ishiban.studio_github import parse_repo_slug


def compose_roadmap_prompt(arguments: dict[str, object]) -> dict[str, object]:
    """Render a roadmap task with the shared prompt domain.

    Example
    -------
    ``compose_roadmap_prompt({...})`` returns the rendered ``prompt`` and its
    ``branch`` without reading a roadmap or saving the supplied template.

    Returns
    -------
    dict[str, object]
        Rendered prompt and branch from ``roadmap_render``.
    """
    frame = object_fields(
        arguments,
        name="roadmap prompt input",
        allowed={
            "repository",
            "source",
            "options",
            "references",
            "task",
            "step",
            "template",
            "branch",
        },
        required={"repository", "source", "options", "references"},
    )
    repository = string_value(frame["repository"], name="repository")
    try:
        repository = "/".join(parse_repo_slug(repository))
        preview_values = {
            key: value for key, value in frame.items() if key != "repository"
        }
        preview = msgspec.convert(preview_values, type=roadmap_render.Preview)
    except msgspec.ValidationError, TypeError:
        invalid_request_error("roadmap prompt input", "is invalid.")
    return roadmap_render.render(repository, preview)
