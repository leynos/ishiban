"""Render the Issue-to-Codex default without GitHub or command side effects."""

import dataclasses as dc
import re
import unicodedata

from ishiban.mcp_composer_support import invalid_request_error, shell_quote


@dc.dataclass(frozen=True, slots=True)
class Issue:
    """Validated issue source used by Codex and legacy Studio recipes."""

    repository: str
    number: int
    title: str
    url: str
    body: str
    prompt: str | None
    coderabbit_prompt: str | None
    roadmap_anchors: tuple[str, ...]


@dc.dataclass(frozen=True, slots=True)
class BasePr:
    """A selected open prerequisite pull request from one repository."""

    repository: str
    number: int
    title: str
    head_ref: str
    state: str


@dc.dataclass(frozen=True, slots=True)
class CodexSettings:
    """Independent prompt controls after the transport has validated types."""

    skills: tuple[str, ...]
    branch: str | None
    use_suggested_branch: bool
    include_coderabbit: bool
    include_post: bool
    include_roadmap: bool
    verb: str
    exec_plan: bool
    should_continue: bool
    base_pr: BasePr | None


def issue_branch(issue: Issue) -> str:
    """Return the NFKD ASCII slug used by the browser's new work branch.

    Returns
    -------
    str
        Suggested branch name with an ASCII slug.

    Examples
    --------
    A title ``Crème brûlée`` becomes ``issue-42-creme-brulee`` for #42.
    """
    normalized = unicodedata.normalize("NFKD", issue.title)
    without_marks = "".join(c for c in normalized if not unicodedata.combining(c))
    slug = re.sub(r"[^a-z0-9]+", "-", without_marks.lower().strip()).strip("-")
    slug = slug[:70].rstrip("-")
    return f"issue-{issue.number}-{slug or 'issue'}"


def _valid_branch(value: str) -> bool:
    """Accept branch names safe to show literally inside Markdown instructions.

    Returns
    -------
    bool
        Whether the name is safe for a copyable prompt.
    """
    return (
        bool(re.fullmatch(r"[A-Za-z0-9_./-]+", value))
        and all(token not in value for token in ("..", "//"))
        and not value.startswith("-")
    )


def _branch(issue: Issue, settings: CodexSettings) -> str | None:
    """Resolve and validate one work branch independently of its starting ref.

    Returns
    -------
    str or None
        Suggested or selected work branch.

    """
    if settings.should_continue and settings.use_suggested_branch:
        return None
    selected = issue_branch(issue) if settings.use_suggested_branch else settings.branch
    if selected is not None:
        selected = selected.strip()
    if selected and not _valid_branch(selected):
        invalid_request_error("work branch", "is invalid.")
    return selected


def _validate(
    issues: tuple[Issue, ...], settings: CodexSettings, branch: str | None
) -> None:
    """Reject missing issue identity and incompatible bundle repositories."""
    first = issues[0]
    if first.number < 1 or not first.title.strip():
        invalid_request_error("issue", "requires a saved number and title.")
    if any(item.repository != first.repository for item in issues):
        invalid_request_error("issues", "must belong to one repository.")
    _validate_base(settings, first.repository, branch)


def _validate_base(
    settings: CodexSettings, repository: str, branch: str | None
) -> None:
    """Reject stale, foreign, parent-owned or self-targeted prerequisites."""
    base = settings.base_pr
    if base is None:
        return
    if not _valid_base(base, repository):
        invalid_request_error(
            "basePr", "must be an open PR in this repository with a valid head."
        )
    if branch is None and not settings.use_suggested_branch:
        invalid_request_error("basePr", "conflicts with the parent session branch.")
    if branch == base.head_ref and not settings.should_continue:
        invalid_request_error("work branch", "must differ from base PR head.")


def _valid_base(base: BasePr, repository: str) -> bool:
    """Check one prerequisite without trusting its caller's repository claim.

    Returns
    -------
    bool
        Whether the PR is open, local and branch-safe.
    """
    if base.repository != repository or base.state != "open":
        return False
    return base.number > 0 and _valid_branch(base.head_ref)


def _title(issue: Issue) -> str:
    """Keep the saved title literal except for session-title whitespace and backticks.

    Returns
    -------
    str
        Clean session title with the issue number.
    """
    return f"{' '.join(issue.title.replace('`', '').split())} (#{issue.number})"


def _action(settings: CodexSettings) -> str:
    """Use design or implementation and the independent continuation choice.

    Returns
    -------
    str
        One verb phrase, such as ``continue designing``.
    """
    if settings.verb == "design":
        return "continue designing" if settings.should_continue else "design"
    return "continue implementing" if settings.should_continue else "implement"


def _plan(settings: CodexSettings) -> list[str]:
    """Add an observable ExecPlan only when selected.

    Returns
    -------
    list[str]
        Zero or one plan instruction.
    """
    if not settings.exec_plan:
        return []
    if settings.should_continue:
        return [
            (
                "Resume the existing ExecPlan where available; otherwise write one "
                "with observable milestones and validation evidence."
            )
        ]
    return [
        (
            "Write an ExecPlan with observable milestones and validation evidence "
            "for the chosen work."
        )
    ]


def _context(issue: Issue, settings: CodexSettings, branch: str | None) -> list[str]:
    """Name the work branch separately from an optional prerequisite head.

    Returns
    -------
    list[str]
        Work context and any branch or stack instructions.
    """
    base = settings.base_pr
    context = f"Repository: {issue.repository}"
    if branch:
        context += f"\nWork branch: {branch}"
    if base:
        context += f"\nStarting ref: {base.head_ref}"
    sections = [context]
    if not settings.should_continue and branch:
        sections.append(
            f"Rename this branch to `{branch}`, tracking `origin/{branch}`."
        )
    if base:
        sections.append(
            "Use $github-stacks to stack this work directly on "
            f"#{base.number} (head `{base.head_ref}`). Target `{base.head_ref}` "
            "with the dependent PR and preserve the existing stack."
        )
    if settings.should_continue:
        sections.append("Reuse the existing work branch, work and any existing PR.")
    return sections


def issue_source_body(issue: Issue, *, include_plan: bool) -> str:
    """Use cleaned source text or combine the supplied plan and issue body.

    Returns
    -------
    str
        Markdown body preserving its substantive source markup. Codex callers
        can remove the leading issue heading after this shared choice.
    """
    if include_plan and issue.prompt is not None:
        return issue.prompt
    if include_plan and issue.coderabbit_prompt:
        brief = re.split(
            r"^\*\*💡 User Tips\*\*", issue.body, maxsplit=1, flags=re.MULTILINE
        )[0]
        return f"{brief.strip()}\n\n### Detailed process\n\n{issue.coderabbit_prompt}"
    return issue.body


def _issues(issues: tuple[Issue, ...], settings: CodexSettings) -> list[str]:
    """Keep multi-issue source boundaries and each canonical URL visible.

    Returns
    -------
    list[str]
        One source section per selected issue.
    """
    sections = []
    for item in issues:
        parts = [f"## #{item.number} {item.title}"] if len(issues) > 1 else []
        source = issue_source_body(item, include_plan=settings.include_coderabbit)
        parts.append(re.sub(r"^#+ [^\n]+\n(?:\n)?", "", source).strip())
        if settings.include_roadmap and item.roadmap_anchors:
            parts.append(f"Roadmap: {', '.join(item.roadmap_anchors)}")
        sections.extend((
            "\n\n".join(part for part in parts if part),
            f"Issue: {item.url}",
        ))
    return sections


def skill_sentence(skills: tuple[str, ...]) -> str:
    """Name the required skill first and deduplicate optional choices.

    Returns
    -------
    str
        One opening skill sentence.
    """
    names = tuple(dict.fromkeys(("codegraph-mcp", *skills)))
    if len(names) == 1:
        return f"Please load the {names[0]} skill."
    return f"Please load the {', '.join(names[:-1])} and {names[-1]} skills."


def _delivery(issues: tuple[Issue, ...], settings: CodexSettings) -> list[str]:
    """Keep implementation-only PR and review instructions out of design work.

    Returns
    -------
    list[str]
        Delivery paragraphs for the selected verb.
    """
    if settings.verb == "design":
        return [
            (
                "Deliver the design and its validation evidence without implementing "
                "the proposed changes."
            )
        ]
    if not settings.include_post:
        return []
    references = ", ".join(f"Closes #{item.number}" for item in issues)
    return [
        "Following implementation, please push and create a draft PR.",
        (
            f"Include (#{issues[0].number}) in the PR title and {references} in the "
            "summary. End the description with a ## References section linking the "
            "Lody session from `echo ${LODY_SESSION_ID}`."
        ),
        (
            "Run all applicable deterministic quality and correctness gates before "
            "each `coderabbit review --agent` milestone review. Clear its concerns "
            "before proceeding. On a review rate limit, foreground `vsleep` for "
            "`$(shuf -i 45-90 -n 1)` minutes, respecting any longer service minimum. "
            "There is no wall-clock deadline; the wakeup tool is unavailable."
        ),
        "Commit changes frequently so the work history is reviewable.",
        (
            "$pr-babysitting merge the PR once it reaches equilibrium. Do not end "
            "your turn until the PR is merged or you have reached an "
            "intractable impasse."
        ),
    ]


def render(issues: tuple[Issue, ...], settings: CodexSettings) -> str:
    """Render the complete copy-only prompt with the browser's section order.

    Returns
    -------
    str
        Copyable prompt; an empty selection yields an empty string.

    Examples
    --------
    With an implementation issue #42, the request starts ``Please implement``
    and ends with the selected issue's URL and implementation delivery text.
    """
    if not issues:
        return ""
    first = issues[0]
    branch = _branch(first, settings)
    _validate(issues, settings, branch)
    title = _title(first)
    preamble = [
        skill_sentence(settings.skills),
        (
            "Use firecrawl-mcp to fill any gaps in your knowledge about open source "
            "tooling."
        ),
        f"Please {_action(settings)} {title}.",
        *_plan(settings),
        *_context(first, settings, branch),
        (
            f"Use `lody session rename --title {shell_quote(title)}` to set the Lody "
            "session title."
        ),
        (
            "Run `echo ${LODY_SESSION_ID}` and add a link to the Lody session "
            "(`https://lody.ai/leynos/sessions/${LODY_SESSION_ID}`) in a comment "
            "on the issue."
        ),
    ]
    delivery = "\n\n".join(_delivery(issues, settings))
    return "\n\n---\n\n".join(
        part
        for part in ("\n\n".join(preamble), *_issues(issues, settings), delivery)
        if part
    )
