"""Pure Markdown CodeRabbit prompt extraction, cleanup, and GIST anchor parsing.

Ports the prompt-extraction and boilerplate-stripping logic from
``issue-to-prompt.js`` v1.9.4 onto raw GitHub Markdown with zero DOM scraping
or I/O.
"""

import re

COMBINED_AGENT_PROMPT_SUMMARIES: tuple[str, ...] = (
    "All AI agent prompts combined",
    "Prompt to implement full plan",
)

_DETAILS_TAG_RE = re.compile(r"<(/?)details\b[^>]*>", re.IGNORECASE)
_SUMMARY_RE = re.compile(r"<summary\b[^>]*>(.*?)</summary>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_FENCE_RE = re.compile(
    r"(?m)^(?P<fence>(?P<char>[`~])(?P=char){2,}+)[^\n]*\n"
    r"(?P<body>.*?)\n(?P=fence)(?P=char)*[ \t]*$",
    re.DOTALL,
)
_TRAYCER_IDE_RE = re.compile(
    r"(?m)^##[ \t]+Import In IDE[ \t]*\r?\n(?:\r?\n)?[^\r\n]*(?:\r?\n)?",
)
_TIP_LINE_RE = re.compile(
    r"(?m)^>[^\n]*For best results, initiate chat on the files "
    r"or code changes\.[^\n]*\r?\n?"
)
_BOILERPLATE_START_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\n?(?:\*\*)?💡 User Tips(?:\*\*)?[\s\S]*$"),
    re.compile(r"\n?## Implementation Steps[\s\S]*$"),
    re.compile(r"\n?### 🚀 Next Steps[\s\S]*$"),
)
_ANCHOR_RE = re.compile(
    r"(?<![A-Za-z0-9./-])(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)"
    r"(?![A-Za-z0-9/-]|\.\d)"
)


def _normalize_newlines(text: str) -> str:
    """Normalize CRLF/CR line endings to LF and strip surrounding whitespace.

    Returns
    -------
    str
        Normalized single-style newline string.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _strip_html(text: str) -> str:
    """Remove inline HTML tags and collapse whitespace inside a summary label.

    Returns
    -------
    str
        Plain summary text suitable for substring matching.
    """
    plain = _HTML_TAG_RE.sub(" ", text)
    return " ".join(plain.split())


def extract_combined_agent_prompt(markdown: str) -> str | None:
    r"""Extract CodeRabbit's combined agent prompt from raw issue/comment Markdown.

    Matches ``<details>`` blocks whose ``<summary>`` contains either
    ``"All AI agent prompts combined"`` or ``"Prompt to implement full plan"``
    and returns the normalized body of the first fenced code block inside it.

    Returns
    -------
    str or None
        Extracted prompt text, or ``None`` when no matching fenced block exists.

    Examples
    --------
    >>> extract_combined_agent_prompt(
    ...     "<details><summary>All AI agent prompts combined</summary>\n"
    ...     "```text\nStep 1\n```\n</details>"
    ... )
    'Step 1'
    """
    normalized = markdown.replace("\r\n", "\n").replace("\r", "\n")
    stack: list[int] = []
    for tag in _DETAILS_TAG_RE.finditer(normalized):
        if not tag.group(1):
            stack.append(tag.end())
            continue
        if not stack:
            continue
        inner = normalized[stack.pop() : tag.start()]
        summary_match = _SUMMARY_RE.search(inner)
        if summary_match is None:
            continue
        summary_text = _strip_html(summary_match.group(1))
        if not any(label in summary_text for label in COMBINED_AGENT_PROMPT_SUMMARIES):
            continue
        remainder = inner[summary_match.end() :]
        fence_match = _FENCE_RE.search(remainder)
        if fence_match is None:
            continue
        prompt = _normalize_newlines(fence_match.group("body"))
        if prompt:
            return prompt
    return None


def clean_issue_markdown(
    markdown: str, *, combined_agent_prompt: str | None = None
) -> str:
    r"""Strip Traycer/CodeRabbit boilerplate and splice any combined prompt.

    Returns
    -------
    str
        Cleaned Markdown body ready for prompt composition.

    Examples
    --------
    >>> clean_issue_markdown(
    ...     "Task\n\n**💡 User Tips**\nNoise", combined_agent_prompt="Do A."
    ... )
    'Task\n\n### Detailed process\n\nDo A.'
    """
    cleaned = _normalize_newlines(markdown)
    cleaned = _TRAYCER_IDE_RE.sub("", cleaned)
    cleaned = _TIP_LINE_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if not combined_agent_prompt:
        return cleaned
    replacement = (
        f"### Detailed process\n\n{_normalize_newlines(combined_agent_prompt)}"
    )
    matches = [
        match
        for pattern in _BOILERPLATE_START_PATTERNS
        if (match := pattern.search(cleaned)) is not None
    ]
    if not matches:
        return f"{cleaned}\n\n{replacement}".strip()
    earliest = min(matches, key=lambda item: item.start())
    return f"{cleaned[: earliest.start()].strip()}\n\n{replacement}".strip()


def extract_roadmap_anchors(*texts: str) -> tuple[str, ...]:
    """Extract deduplicated dotted GIST roadmap anchors in first-seen order.

    Ignores version tokens (such as ``v1.9.4``) and four-digit dates (such as
    ``2026.12.11``).

    Returns
    -------
    tuple[str, ...]
        Unique dotted anchor strings (for example ``('4.2.1', '16.2.3')``).

    Examples
    --------
    >>> extract_roadmap_anchors("Task (4.2.1)", "See 4.2.1 and 16.2.3")
    ('4.2.1', '16.2.3')
    """
    seen: list[str] = []
    for text in texts:
        for match in _ANCHOR_RE.finditer(text):
            anchor = match.group(1)
            if anchor not in seen:
                seen.append(anchor)
    return tuple(seen)
