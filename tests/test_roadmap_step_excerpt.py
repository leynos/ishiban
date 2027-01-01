"""Preserve selected roadmap steps as exact, scoped source Markdown."""

import pytest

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


def test_step_excerpt_rejects_ambiguous_selectors() -> None:
    """Never guess which of two matching phases or steps the caller meant."""
    assert step_excerpt(f"{SOURCE}\n## 2. Duplicate phase", "2", "2.2") is None, (
        "Reject a repeated phase number even if only one phase contains the step."
    )
    assert step_excerpt(f"{SOURCE}\n### 2.2. Duplicate step", "2", "2.2") is None, (
        "Reject a repeated step number in the same phase."
    )


@pytest.mark.parametrize(
    "body",
    [
        "```md\n    ```\n### 2.2. Literal heading\n   ````\nTrailing note.",
        "<!--\n### 2.2. Comment\n-->",
        "<!-- disabled\n~~~\n### 2.2. Example\n-->",
        "- [ ] 2.1.1 Build\n  ### Details\n  ### 2.2. Nested",
        "- [ ] 2.1.1 Build\nlazy continuation\n  ### 2.2. Nested",
        "- [ ] 2.1.1 Build\n\n  ### Details\n  Extra context",
        "1. Notes\n\n   ### 2.2. Nested",
        "~~~\n<!--\n~~~\n<!-- closed -->",
    ],
)
def test_only_root_headings_delimit_steps(body: str) -> None:
    """Keep original non-structural headings and find the next real sibling."""
    phase = "## 2. Delivery"
    first = f"### 2.1. Build\n{body}\n- [ ] 2.1.2 Verify"
    second = "### 2.2. Ship"
    source = "\n".join([phase, first, second])
    assert step_excerpt(source, "2", "2.1") == f"{phase}\n\n{first}", (
        "Keep the tasks following a comment or a list heading."
    )
    assert step_excerpt(source, "2", "2.2") == f"{phase}\n\n{second}", (
        "Only the root heading can name the next step."
    )
