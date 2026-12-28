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

_SUMMARY_RE = re.compile(r"<summary\b[^>]*>(.*?)</summary>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_FENCE_RE = re.compile(
    r"^(?P<indent> {0,3})(?P<fence>(?P<char>[`~])(?P=char){2,}+)[^\n]*\n"
    r"(?P<body>(?:.*?\n)??) {0,3}(?P=fence)(?P=char)*[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
# A fence matches as one token, so a tag quoted inside it never counts.
_FENCE_OR_DETAILS_RE = re.compile(
    rf"{_FENCE_RE.pattern}|(?P<tag><(?P<close>/?)details\b[^>]*>)",
    _FENCE_RE.flags | re.IGNORECASE,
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


def _closed_details(markdown: str) -> list[str]:
    """Collect the content of each balanced details block, innermost first.

    Returns
    -------
    list of str
        For example, ``<details>A</details>`` gives ``["A"]``.
    """
    blocks: list[str] = []
    stack: list[int] = []
    for tag in _FENCE_OR_DETAILS_RE.finditer(markdown):
        if tag.group("tag") is None:
            continue
        if not tag.group("close"):
            stack.append(tag.end())
        elif stack:
            blocks.append(markdown[stack.pop() : tag.start()])
    return blocks


def _labelled_prompt(block: str) -> str | None:
    """Read the first fence of a block whose summary names a combined prompt.

    Returns
    -------
    str or None
        The prompt, or None for another summary or an empty fence.
    """
    summary = _SUMMARY_RE.search(block)
    if summary is None:
        return None
    label = _strip_html(summary.group(1))
    if not any(name in label for name in COMBINED_AGENT_PROMPT_SUMMARIES):
        return None
    fence = _FENCE_RE.search(block[summary.end() :])
    return None if fence is None else _fenced_text(fence) or None


def _fenced_text(fence: re.Match[str]) -> str:
    """Remove up to the opening fence's own indentation from each line.

    Returns
    -------
    str
        For example, a fence indented by two spaces shifts its text left by two.
    """
    indent = len(fence.group("indent"))
    return _normalize_newlines(
        re.sub(rf"(?m)^ {{0,{indent}}}", "", fence.group("body"))
    )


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
    prompts = (_labelled_prompt(block) for block in _closed_details(normalized))
    return next((prompt for prompt in prompts if prompt is not None), None)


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
