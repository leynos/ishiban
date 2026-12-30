"""Assemble immutable prompt facts from the selected roadmap, without inference.

Each preview supplies a ``Task`` or ``Step``. The renderer overlays its facts
on the operator's settings, so templates and profiles cannot change source
identity, status or path. An explicit branch can override the suggested name
after ``operator_branch`` validates it.
"""

import re
import unicodedata

import msgspec

_MAX_BRANCH = 200
_BRANCH = re.compile(r"[^\s\x00-\x1f\x7f~^:?*\[\\]+")
# Forms that Git refuses as a branch, and the two names it reads as the current one.
_BRANCH_MISUSE = re.compile(
    r"\.\.|@\{|//|/\.|\.lock(?:/|\Z)|\A[-/.]|[/.]\Z|\A(?:@|HEAD)\Z"
)
_MAX_NUMBER = 64
_MAX_STEP_TASKS = 256
_MAX_STEP_SOURCE = 131072
_STEP_TOO_LARGE = "Step source exceeds the prompt limit."


class Section(msgspec.Struct, forbid_unknown_fields=True):
    """Retain a Markdown heading and its introduction, for example phase 2."""

    number: str
    title: str
    heading: str
    intro: str
    level: int


class Task(msgspec.Struct, forbid_unknown_fields=True):
    """One selected task, including its source lines and contextual headings."""

    number: str
    text: str
    block: str
    checked: bool
    path: str
    sections: list[Section]


class Step(msgspec.Struct, forbid_unknown_fields=True):
    """One whole step with source Markdown and its ordered task facts."""

    number: str
    title: str
    question: str | None
    phase_number: str = msgspec.field(name="phaseNumber")
    phase_title: str = msgspec.field(name="phaseTitle")
    markdown: str
    path: str
    tasks: list[Task]


def operator_branch(name: str) -> str:
    """Accept a typed branch that Git and a prompt line can both hold.

    Returns
    -------
    str
        The unchanged name, for example ``"feature/2-2-1"``.

    Raises
    ------
    ValueError
        The name exceeds the length limit or fails the branch rules.
    """
    is_usable = _BRANCH.fullmatch(name) and not _BRANCH_MISUSE.search(name)
    if len(name) > _MAX_BRANCH or not is_usable:
        message = "Use a branch name that Git accepts, up to 200 characters."
        raise ValueError(message)
    return name


def slugify(value: str) -> str:
    """Convert, for example, 'Café API' to 'cafe-api'.

    Returns
    -------
    str
        Lowercase ASCII words separated by hyphens.
    """
    plain = unicodedata.normalize("NFKD", value).lower()
    cleaned = "".join(c for c in plain if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"['\u2019`]", "", cleaned)).strip("-")


def _title(text: str) -> str:
    """Keep the first sentence, removing link destinations and status markers.

    Returns
    -------
    str
        Clean text for a session title.
    """
    plain = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    first = re.split(
        r"(?<=[.!?])\s+(?=[A-Z\[(`])", " ".join(plain.split()), maxsplit=1
    )[0]
    return re.sub(r"\s*[—\u2013-]+\s*done\.?$", "", first, flags=re.IGNORECASE).rstrip(
        ". "
    )


def _short_name(title: str) -> str:
    """Use the reference plugin's offline, eight-word fallback.

    Returns
    -------
    str
        Words used in the deterministic branch slug.
    """
    words = re.sub(
        r"^(?:add|establish|implement|create|introduce|provide|build|define|set up)\s+",
        "",
        title,
        flags=re.IGNORECASE,
    )
    words = re.sub(r"^(?:the|a|an)\s+", "", words, flags=re.IGNORECASE)
    words = re.sub(r"\bwith (?:the|an|a) ", "with ", words, flags=re.IGNORECASE)
    base = words if len(words.split()) > 1 else title
    short = " ".join(base.split()[:8]).rstrip(",;:")
    return short[:1].upper() + short[1:]


def _valid_number(number: str, *, minimum_dots: int = 2) -> bool:
    """Accept bounded dotted numbers such as task 2.1.3 or step 2.1.

    Returns
    -------
    bool
        Whether the number contains enough ASCII numeric components.
    """
    if len(number) > _MAX_NUMBER:
        return False
    if number.count(".") < minimum_dots:
        return False
    return re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", number) is not None


def facts(repository: str, task: Task) -> dict[str, object]:
    """Supply the selected task's keys after defaults, for example 'task.checked'.

    The browser chooses the task from the source that it was served and sends it
    back. The result is text for the operator to review, so this function checks
    the anchor and does not read the roadmap again.

    Returns
    -------
    dict
        Prompt variables and a deterministic branch for the CLI.

    Raises
    ------
    ValueError
        If the selected anchor is not a dotted roadmap number.
    """
    if not _valid_number(task.number):
        message = "Invalid task number."
        raise ValueError(message)
    title = _title(task.text)
    short = _short_name(title)
    owner, _, repo = repository.partition("/")
    sections = [msgspec.to_builtins(s) for s in task.sections]
    parts = [(s.heading + "\n\n" + s.intro).strip() for s in task.sections]
    return {
        "branch": slugify(f"{task.number}-{short}")[:120].rstrip("-"),
        "roadmap": {"owner": owner, "repo": repo, "path": task.path},
        "task": {**msgspec.to_builtins(task), "title": title, "short_name": short},
        "sections": sections,
        "phase": sections[0] if sections else None,
        "step": sections[-1] if len(sections) > 1 else None,
        "roadmap_excerpt": "\n\n".join([*parts, task.block.strip()]),
    }


def _check_step_identity(step: Step) -> None:
    """Refuse a step whose phase or task number is ambiguous.

    Raises
    ------
    ValueError
        The step number is invalid or its hierarchy is inconsistent.
    """
    if not _valid_number(step.number, minimum_dots=1):
        message = "Invalid step number."
        raise ValueError(message)
    if not step.number.startswith(f"{step.phase_number}."):
        message = "Step does not belong to phase."
        raise ValueError(message)
    if any(_invalid_step_task(task, step) for task in step.tasks):
        message = "Step tasks do not match their parent."
        raise ValueError(message)


def _invalid_step_task(task: Task, step: Step) -> bool:
    """Check a task number against its selected step.

    Returns
    -------
    bool
        Whether the task number is malformed or belongs elsewhere.
    """
    return not _valid_number(task.number) or not task.number.startswith(
        f"{step.number}."
    )


def _check_step_size(step: Step) -> None:
    """Limit source text and loop width before converting task facts.

    Raises
    ------
    ValueError
        The task count or source size exceeds the prompt budget.
    """
    if len(step.tasks) > _MAX_STEP_TASKS:
        raise ValueError(_STEP_TOO_LARGE)
    if len(step.markdown.encode()) > _MAX_STEP_SOURCE:
        raise ValueError(_STEP_TOO_LARGE)
    if sum(len(task.block.encode()) for task in step.tasks) > _MAX_STEP_SOURCE:
        raise ValueError(_STEP_TOO_LARGE)


def step_facts(repository: str, step: Step) -> dict[str, object]:
    """Supply bounded, source-owned facts for a whole numbered step.

    For example, a step ``2.2`` exposes its two task blocks in source order
    through ``tasks`` and the complete source through ``roadmap_excerpt``.

    Returns
    -------
    dict[str, object]
        Branch, phase, step, tasks and original Markdown for Jinja.
    """
    _check_step_identity(step)
    _check_step_size(step)
    branch = slugify(f"{step.number}-{step.title}")[:120].rstrip("-")
    task_data = [msgspec.to_builtins(task) for task in step.tasks]
    step_data = {**msgspec.to_builtins(step), "tasks": task_data}
    return {
        "branch": branch,
        "roadmap": {
            "owner": repository.partition("/")[0],
            "repo": repository.partition("/")[2],
            "path": step.path,
        },
        "phase": {"number": step.phase_number, "title": step.phase_title},
        "step": step_data,
        "tasks": task_data,
        "roadmap_excerpt": step.markdown,
    }
