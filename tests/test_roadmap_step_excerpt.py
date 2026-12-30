"""Preserve selected roadmap steps as exact, scoped source Markdown."""

from ishiban.roadmap_step_excerpt import step_excerpt

SOURCE = "\n".join([
    "# Roadmap",
    "## 2. Delivery",
    "Phase introduction.",
    "",
    "### 2.1. Earlier",
    "- [x] 2.1.1 Done",
    "### 2.2. Target",
    "Question: Why?",
    "- [ ] 2.2.1 Ship",
    "  - [ ] Nested detail",
    "  - Requires 2.1.1",
    "#### Deferred scope",
    "Trailing note.",
    "```md",
    "### 9.9. False heading",
    "```other",
    "### 9.8. Still fenced",
    "```",
    "### 2.3. Later",
    "- [ ] 2.3.1 Keep out",
])


def test_step_excerpt_keeps_phase_context_and_complete_step() -> None:
    """Return source text including nested detail but no sibling step."""
    assert step_excerpt(SOURCE, "2", "2.2") == "\n".join([
        "## 2. Delivery",
        "Phase introduction.",
        "",
        "### 2.2. Target",
        "Question: Why?",
        "- [ ] 2.2.1 Ship",
        "  - [ ] Nested detail",
        "  - Requires 2.1.1",
        "#### Deferred scope",
        "Trailing note.",
        "```md",
        "### 9.9. False heading",
        "```other",
        "### 9.8. Still fenced",
        "```",
    ]), "Keep context, nested text and fenced examples in source order."


def test_step_excerpt_rejects_missing_or_literal_sections() -> None:
    """Do not infer a step from a different phase or a fenced example."""
    assert step_excerpt(SOURCE, "2", "2.4") is None, "Reject a missing step."
    assert step_excerpt(SOURCE, "3", "2.2") is None, "Reject a foreign phase."
    assert step_excerpt(SOURCE, "2", "9.9") is None, "Ignore fenced headings."
    assert step_excerpt(SOURCE, "2", "9.8") is None, (
        "An annotated fence does not close the block."
    )


def test_indented_marker_keeps_example_inside_step() -> None:
    """A four-space marker is literal even when a sibling number follows."""
    phase = "## 2. Delivery"
    first = "\n".join([
        "### 2.1. Example",
        "```md",
        "    ```",
        "### 2.2. Literal heading",
        "   ````",
        "Trailing note.",
    ])
    second = "### 2.2. Real sibling"
    source = "\n".join([phase, first, second])
    assert step_excerpt(source, "2", "2.1") == f"{phase}\n\n{first}", (
        "Retain all example lines and the trailing note."
    )
    assert step_excerpt(source, "2", "2.2") == f"{phase}\n\n{second}", (
        "Only the real sibling can supply the next step."
    )


def test_step_excerpt_rejects_ambiguous_selectors() -> None:
    """Never guess which of two matching phases or steps the caller meant."""
    assert step_excerpt(f"{SOURCE}\n## 2. Duplicate phase", "2", "2.2") is None, (
        "Reject a repeated phase number even if only one phase contains the step."
    )
    assert step_excerpt(f"{SOURCE}\n### 2.2. Duplicate step", "2", "2.2") is None, (
        "Reject a repeated step number in the same phase."
    )
