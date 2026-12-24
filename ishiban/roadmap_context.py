"""Assemble immutable prompt facts from the selected roadmap, without inference.

The browser sends a ``Task`` with each preview, and ``roadmap_prompt_api``
decodes it. ``roadmap_render`` lays ``facts`` over the operator's settings, so
no template or profile can change the task's identity, status or path.
"""

import re
import unicodedata

import msgspec

_MAX_NUMBER = 64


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
    if (
        not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,}", task.number)
        or len(task.number) > _MAX_NUMBER
    ):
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
