"""Compose issue and roadmap prompt text using pure application domains."""

import dataclasses as dc
import re

from ishiban import issue_codex_composer
from ishiban.mcp_composer_support import (
    boolean_value,
    invalid_request_error,
    object_fields,
    optional_string,
    string_list,
    string_value,
)

_RECIPES = {
    "execplan": (
        "Write an ExecPlan with observable milestones. Follow it through "
        "implementation and record validation evidence."
    ),
    "tdd": (
        "Reproduce the failure with a failing regression test. Make the smallest "
        "fix, then refactor with the tests green."
    ),
    "stacked": (
        "Order the changes by dependency. Prepare a focused pull request for each "
        "step, based on its predecessor."
    ),
    "spike": (
        "Investigate the requirements, compare feasible designs and report risks, "
        "evidence and a recommendation. Leave production code unchanged."
    ),
    "codex": (
        "Implement the issue requirements in this checkout. Follow AGENTS.md and "
        "verify the acceptance criteria."
    ),
}
_ISSUE_FIELDS = frozenset({
    "repository",
    "issueNumber",
    "title",
    "url",
    "labels",
    "bodyMarkdown",
    "promptMarkdown",
    "coderabbitPromptMarkdown",
    "roadmapAnchors",
})
_ISSUE_REQUIRED = _ISSUE_FIELDS - {"promptMarkdown"}
_REQUEST_FIELDS = frozenset({
    "issues",
    "recipeId",
    "selectedSkills",
    "includeCoderabbitPrompt",
    "includePostInstructions",
    "includeRoadmapAnchors",
    "branch",
    "verb",
    "execPlan",
    "shouldContinue",
    "basePr",
})


@dc.dataclass(frozen=True, slots=True)
class _IssueRequest(issue_codex_composer.CodexSettings):
    """All validated controls that affect an issue prompt."""

    issues: tuple[issue_codex_composer.Issue, ...]
    recipe_id: str
    recipe: str


def _read_base_pr(value: object) -> issue_codex_composer.BasePr | None:
    """Validate a closed prerequisite descriptor from the UI or MCP caller.

    Returns
    -------
    BasePr or None
        A selected PR, or no prerequisite.
    """
    if value is None:
        return None
    frame = object_fields(
        value,
        name="basePr",
        allowed={"repository", "number", "title", "headRef", "state"},
        required={"repository", "number", "title", "headRef", "state"},
    )
    number = frame["number"]
    if type(number) is not int:
        invalid_request_error("basePr.number", "must be an integer.")
    return issue_codex_composer.BasePr(
        repository=string_value(frame["repository"], name="basePr.repository"),
        number=number,
        title=string_value(frame["title"], name="basePr.title"),
        head_ref=string_value(frame["headRef"], name="basePr.headRef"),
        state=string_value(frame["state"], name="basePr.state"),
    )


def _read_issue(value: object, index: int) -> issue_codex_composer.Issue:
    """Validate one issue object before it is interpolated into Markdown.

    Returns
    -------
    Issue
        Issue text and evidence in the UI's source shape.

    """
    frame = object_fields(
        value,
        name=f"issues[{index}]",
        allowed=_ISSUE_FIELDS,
        required=_ISSUE_REQUIRED,
    )
    issue_number = frame["issueNumber"]
    if type(issue_number) is not int or issue_number < 1:
        invalid_request_error(
            f"issues[{index}].issueNumber", "must be a positive integer."
        )
    coderabbit_prompt = frame["coderabbitPromptMarkdown"]
    if coderabbit_prompt is not None and not isinstance(coderabbit_prompt, str):
        invalid_request_error(
            f"issues[{index}].coderabbitPromptMarkdown", "must be a string or null."
        )
    return issue_codex_composer.Issue(
        repository=string_value(
            frame["repository"], name=f"issues[{index}].repository"
        ),
        number=issue_number,
        title=string_value(frame["title"], name=f"issues[{index}].title"),
        url=string_value(frame["url"], name=f"issues[{index}].url"),
        body=string_value(frame["bodyMarkdown"], name=f"issues[{index}].bodyMarkdown"),
        prompt=optional_string(frame, "promptMarkdown"),
        coderabbit_prompt=coderabbit_prompt,
        roadmap_anchors=string_list(
            frame["roadmapAnchors"], name=f"issues[{index}].roadmapAnchors"
        ),
    )


def _read_issue_request(arguments: dict[str, object]) -> _IssueRequest:
    """Validate every choice before composing an issue bundle.

    Returns
    -------
    _IssueRequest
        Validated issues and composer controls.

    """
    frame = object_fields(
        arguments,
        name="issue prompt input",
        allowed=_REQUEST_FIELDS,
        required={"issues"},
    )
    raw_issues = frame["issues"]
    if not isinstance(raw_issues, list):
        invalid_request_error("issues", "must be an array.")
    issues = tuple(_read_issue(value, index) for index, value in enumerate(raw_issues))
    recipe_id = string_value(frame.get("recipeId", "codex"), name="recipeId")
    try:
        recipe = _RECIPES[recipe_id]
    except KeyError:
        invalid_request_error("recipeId", "is not a supported Studio recipe.")
    skills = string_list(
        frame.get("selectedSkills", ["rust-router", "hexagonal-architecture"]),
        name="selectedSkills",
    )
    options = tuple(
        boolean_value(frame.get(key, True), name=key)
        for key in (
            "includeCoderabbitPrompt",
            "includePostInstructions",
            "includeRoadmapAnchors",
        )
    )
    branch = optional_string(frame, "branch", allow_null=True)
    verb = string_value(frame.get("verb", "implement"), name="verb")
    if verb not in {"design", "implement"}:
        invalid_request_error("verb", "must be design or implement.")
    return _IssueRequest(
        issues=issues,
        recipe_id=recipe_id,
        recipe=recipe,
        skills=skills,
        branch=branch,
        use_suggested_branch="branch" not in frame,
        include_coderabbit=options[0],
        include_post=options[1],
        include_roadmap=options[2],
        verb=verb,
        exec_plan=boolean_value(frame.get("execPlan", False), name="execPlan"),
        should_continue=boolean_value(
            frame.get("shouldContinue", False), name="shouldContinue"
        ),
        base_pr=_read_base_pr(frame.get("basePr")),
    )


def _issue_branch(issue: issue_codex_composer.Issue) -> str:
    """Suggest the issue branch used by the browser composer.

    Returns
    -------
    str
        An ASCII branch slug based on the issue number and title.
    """
    words = re.sub(r"[^a-z0-9]+", "-", issue.title.lower())
    slug = re.sub(r"^-|-$", "", words[:70])
    return f"issue-{issue.number}-{slug or 'task'}"


def _work_context(issue: issue_codex_composer.Issue, request: _IssueRequest) -> str:
    """Format repository context and the selected or suggested branch.

    Returns
    -------
    str
        Repository and optional branch lines for the prompt.
    """
    selected = _issue_branch(issue) if request.use_suggested_branch else request.branch
    if isinstance(selected, str):
        selected = selected.strip()
    if selected:
        return f"Repository: {issue.repository}\nBranch: {selected}"
    return f"Repository: {issue.repository}"


def _issue_sections(
    issue: issue_codex_composer.Issue, request: _IssueRequest
) -> list[str]:
    """Format one issue and its selected roadmap evidence.

    Returns
    -------
    list[str]
        One issue section and, when enabled, its roadmap anchor section.
    """
    body = issue_codex_composer.issue_source_body(
        issue, include_plan=request.include_coderabbit
    )
    sections = [f"## #{issue.number} {issue.title}\n{issue.url}\n\n{body}"]
    if request.include_roadmap and issue.roadmap_anchors:
        sections.append(f"Roadmap: {', '.join(issue.roadmap_anchors)}")
    return sections


def _format_issue_prompt(request: _IssueRequest) -> str:
    """Join validated recipe, issue evidence and optional PR instructions.

    Returns
    -------
    str
        Prompt Markdown in the same section order as the issue composer.
    """
    if not request.issues:
        return ""
    first = request.issues[0]
    if len({issue.repository.casefold() for issue in request.issues}) > 1:
        invalid_request_error("issues", "must belong to one repository.")
    sections = [
        issue_codex_composer.skill_sentence(request.skills),
        request.recipe,
        _work_context(first, request),
    ]
    for issue in request.issues:
        sections.extend(_issue_sections(issue, request))
    if request.include_post and request.recipe_id != "spike":
        references = ", ".join(f"Closes #{issue.number}" for issue in request.issues)
        sections.append(
            "Update relevant documentation, run repository checks and report "
            "the results. "
            "Include these references in the PR description:\n" + references
        )
    return "\n\n".join(sections)


def _utf16_length(text: str) -> int:
    """Count JavaScript string units so preview metrics match the UI.

    Returns
    -------
    int
        Number of UTF-16 code units in the prompt.
    """
    return len(text.encode("utf-16-le")) // 2


def compose_issue_prompt(arguments: dict[str, object]) -> dict[str, object]:
    """Build issue Markdown and the Studio's preview metrics.

    Example
    -------
    ``compose_issue_prompt({...})`` returns ``{"prompt": "...", ...}`` and
    never reads GitHub or launches a session.

    Returns
    -------
    dict[str, object]
        Prompt text, UTF-16 character count and approximate token count.

    """
    request = _read_issue_request(arguments)
    if request.recipe_id == "codex":
        prompt = issue_codex_composer.render(request.issues, request)
    else:
        prompt = _format_issue_prompt(request)
    characters = _utf16_length(prompt)
    return {
        "prompt": prompt,
        "characters": characters,
        "estimatedTokens": (characters + 3) // 4,
    }
