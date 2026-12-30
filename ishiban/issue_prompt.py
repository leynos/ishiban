"""Pure Markdown combined-plan extraction, cleanup, and GIST anchor parsing.

Ports the prompt-extraction and boilerplate-stripping logic from
``issue-to-prompt.js`` v1.9.4 onto raw GitHub Markdown with zero DOM scraping
or I/O.
"""

import html
import re

COMBINED_AGENT_PROMPT_SUMMARIES: tuple[str, ...] = (
    "All AI agent prompts combined",
    "Prompt to implement full plan",
)

_SUMMARY_RE = re.compile(r"<summary\b[^>]*>(.*?)</summary>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_PRE_CODE_RE = re.compile(
    r"<pre\b[^>]*>\s*<code\b[^>]*>(.*?)</code>\s*</pre>", re.IGNORECASE | re.DOTALL
)
_PRE_RE = re.compile(r"<pre\b[^>]*>(.*?)</pre>", re.IGNORECASE | re.DOTALL)
_CLIPBOARD_RE = re.compile(
    r"<clipboard-copy\b[^>]*\bvalue=([\"'])(.*?)\1", re.IGNORECASE | re.DOTALL
)
_DIV_TAG_RE = re.compile(r"</?div\b[^>]*>", re.IGNORECASE)
_CHROME_CLASSES = (
    "zeroclipboard-container",
    "js-render-enrichment-loader",
    "js-render-enrichment-target",
    "TaskListItem-module__drag-drop-container",
    "TaskListItemActionsContainer",
)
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
    re.compile(r"(?m)^(?:\*\*)?💡 User Tips(?:\*\*)?"),
    re.compile(r"(?m)^## Implementation Steps"),
    re.compile(r"(?m)^### 🚀 Next Steps"),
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


def _details_spans(
    markdown: str,
) -> tuple[list[tuple[int, int, int, int]], list[int]]:
    """Find balanced details and unfinished openers outside fenced examples.

    Returns
    -------
    tuple[list[tuple[int, int, int, int]], list[int]]
        Each closed block's outer and content offsets, then unmatched starts.
    """
    closed: list[tuple[int, int, int, int]] = []
    stack: list[tuple[int, int]] = []
    for tag in _FENCE_OR_DETAILS_RE.finditer(markdown):
        if tag.group("tag") is None:
            continue
        if not tag.group("close"):
            stack.append((tag.start(), tag.end()))
        elif stack:
            opening, content_start = stack.pop()
            closed.append((opening, content_start, tag.start(), tag.end()))
    return closed, [opening for opening, _ in stack]


def _closed_details(markdown: str) -> list[str]:
    """Collect balanced details content in source order, outer blocks first.

    Returns
    -------
    list of str
        For example, ``<details>A</details>`` gives ``["A"]``.
    """
    closed, _ = _details_spans(markdown)
    return [markdown[content:end] for _, content, end, _ in sorted(closed)]


def _without_ranges(markdown: str, ranges: list[tuple[int, int]]) -> str:
    """Drop sorted source spans, including nested ones, without touching text.

    Returns
    -------
    str
        Remaining Markdown in its original order.
    """
    cursor = 0
    parts: list[str] = []
    for start, end in sorted(ranges):
        if start >= cursor:
            parts.append(markdown[cursor:start])
            cursor = end
    parts.append(markdown[cursor:])
    return "".join(parts)


def _without_details(markdown: str) -> str:
    """Remove raw HTML details blocks while leaving fenced examples intact.

    Returns
    -------
    str
        Markdown without collapsed source controls or duplicate plans.
    """
    closed, unclosed = _details_spans(markdown)
    removed = [(start, end) for start, _, _, end in closed]
    if unclosed:
        removed.append((unclosed[0], len(markdown)))
    return _without_ranges(markdown, removed)


def _is_chrome_div(opener: str, body: str) -> bool:
    """Recognize only source markup known to be presentation chrome.

    Returns
    -------
    bool
        Whether a balanced div can be omitted from a prompt.
    """
    if any(name in opener for name in _CHROME_CLASSES):
        return True
    if 'id="DndDescribedBy' in opener or 'id="DndLiveRegion' in opener:
        return True
    return "markdown-alert-tip" in opener and "For best results" in body


def _without_chrome_divs(markdown: str) -> str:
    """Remove balanced raw HTML control blocks, retaining adjacent fallback text.

    Returns
    -------
    str
        Source without known GitHub, Traycer and chat-tip chrome.
    """
    stack: list[tuple[int, str]] = []
    removed: list[tuple[int, int]] = []
    for tag in _DIV_TAG_RE.finditer(markdown):
        if not tag.group(0).startswith("</"):
            stack.append((tag.start(), tag.group(0)))
            continue
        if not stack:
            continue
        start, opener = stack.pop()
        if _is_chrome_div(opener, markdown[start : tag.end()]):
            removed.append((start, tag.end()))
    return _without_ranges(markdown, removed)


def _clean_outside_fences(markdown: str) -> tuple[str, list[tuple[int, int]]]:
    """Clean source chrome and blank lines without touching preformatted text.

    Returns
    -------
    tuple[str, list[tuple[int, int]]]
        Cleaned Markdown and its fenced ranges for boilerplate matching.
    """
    parts: list[str] = []
    fences: list[tuple[int, int]] = []
    cursor = 0
    length = 0
    for fence in _FENCE_RE.finditer(markdown):
        source = _without_chrome_divs(markdown[cursor : fence.start()])
        outside = _TIP_LINE_RE.sub("", _TRAYCER_IDE_RE.sub("", source))
        outside = re.sub(r"\n{3,}", "\n\n", outside)
        parts.append(outside)
        length += len(outside)
        content = fence.group(0)
        parts.append(content)
        fences.append((length, length + len(content)))
        length += len(content)
        cursor = fence.end()
    source = _without_chrome_divs(markdown[cursor:])
    outside = _TIP_LINE_RE.sub("", _TRAYCER_IDE_RE.sub("", source))
    parts.append(re.sub(r"\n{3,}", "\n\n", outside))
    return "".join(parts), fences


def _outside_fence(position: int, fences: list[tuple[int, int]]) -> bool:
    """Tell a real boilerplate marker from the same text inside an example.

    Returns
    -------
    bool
        Whether the position is outside every fenced range.
    """
    return not any(start <= position < end for start, end in fences)


def _preformatted_prompt(source: str) -> str | None:
    """Read HTML pre-code, pre or clipboard text when no fence exists.

    Returns
    -------
    str or None
        First non-empty preformatted prompt from the source block.
    """
    for pattern in (_PRE_CODE_RE, _PRE_RE, _CLIPBOARD_RE):
        match = pattern.search(source)
        if match is not None:
            value = match.group(2) if pattern is _CLIPBOARD_RE else match.group(1)
            text = html.unescape(_HTML_TAG_RE.sub("", value))
            return _normalize_newlines(text) or None
    return None


def _labelled_prompt(block: str) -> str | None:
    """Read a usable combined plan from one directly labelled details block.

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
    source = block[summary.end() :]
    fence = _FENCE_RE.search(source)
    if fence is not None:
        return _fenced_text(fence) or None
    return _preformatted_prompt(source)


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


def choose_combined_prompt(body: str, comment_prompt: str | None) -> str | None:
    """Prefer the latest separate plan, then the issue body's own block.

    Returns
    -------
    str or None
        One combined plan, or None when neither source supplies one.
    """
    return (
        comment_prompt
        if comment_prompt is not None
        else extract_combined_agent_prompt(body)
    )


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
    normalized = markdown.replace("\r\n", "\n").replace("\r", "\n")
    cleaned, fences = _clean_outside_fences(_without_details(normalized))
    if not combined_agent_prompt:
        return cleaned.strip()
    replacement = (
        f"### Detailed process\n\n{_normalize_newlines(combined_agent_prompt)}"
    )
    matches = [
        match
        for pattern in _BOILERPLATE_START_PATTERNS
        for match in pattern.finditer(cleaned)
        if _outside_fence(match.start(), fences)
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
