"""Verify pure Markdown CodeRabbit prompt extraction, cleanup, and anchor parsing."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ishiban.issue_prompt import (
    choose_combined_prompt,
    clean_issue_markdown,
    extract_combined_agent_prompt,
    extract_roadmap_anchors,
)
from ishiban.studio_github_readers import decode_graphql_comments


@pytest.mark.parametrize(
    "summary",
    [
        "🤖 All AI agent prompts combined",
        "Prompt to implement full plan",
    ],
    ids=["combined-prompts", "full-plan-prompt"],
)
def test_extracts_combined_agent_prompt_from_details_fence(summary: str) -> None:
    """VER-004: Both CodeRabbit combined summary labels extract the inner prompt."""
    markdown = (
        "## Summary\r\n"
        f"<details>\r\n<summary>{summary}</summary>\r\n\r\n"
        "```markdown\r\n"
        "Implement step 1.\r\nImplement step 2.\r\n"
        "```\r\n</details>\r\n"
    )
    extracted = extract_combined_agent_prompt(markdown)
    assert extracted == "Implement step 1.\nImplement step 2.", (
        "Combined prompt must normalize CRLF and trim surrounding whitespace."
    )


def test_ignores_per_phase_prompts_and_missing_fences() -> None:
    """VER-004 negative control: Per-phase or unfenced details return None."""
    per_phase = (
        "<details><summary>Prompt for Phase 1</summary>\n"
        "```text\nPhase 1 only\n```\n</details>"
    )
    assert extract_combined_agent_prompt(per_phase) is None, (
        "Per-phase prompts must not be treated as a combined full-plan prompt."
    )
    no_fence = (
        "<details><summary>All AI agent prompts combined</summary>\n"
        "Plain prose without a code fence.\n</details>"
    )
    assert extract_combined_agent_prompt(no_fence) is None, (
        "Details blocks lacking a fenced prompt must return None."
    )


@pytest.mark.parametrize(
    "template",
    [
        "<details><summary>Plan</summary>\n{block}\n</details>",
        "<details><summary>Phase 1</summary>\n```\nPart\n```\n</details>\n{block}",
        "</details>\n{block}",
        "<details><summary>Never closed</summary>\n{block}",
        (
            "<details><summary>All AI agent prompts combined</summary>\n"
            "<details><summary>Notes</summary>Later</details>\n"
            "```\nShip it.\n```\n</details>"
        ),
    ],
    ids=["nested", "after-a-sibling", "stray-close", "unclosed-outer", "outer"],
)
def test_finds_the_combined_prompt_among_other_details(template: str) -> None:
    """Pair each closing tag with its own opening tag."""
    block = (
        "<details><summary>All AI agent prompts combined</summary>\n"
        "```\nShip it.\n```\n</details>"
    )
    markdown = template.format(block=block)
    assert extract_combined_agent_prompt(markdown) == "Ship it.", (
        "Read the block whose own summary names the combined prompt."
    )


def test_clean_issue_markdown_strips_traycer_and_coderabbit_boilerplate() -> None:
    """Port of issue-to-prompt.js v1.9.4 strips Traycer and CodeRabbit tails."""
    raw = (
        "# Heading\n\n"
        "Real requirement body.\n\n"
        "## Import In IDE\n\n"
        "[Open in VS Code](https://example.invalid)\n\n"
        "More detail.\n\n"
        "**💡 User Tips**\n"
        "Noise to drop.\n\n"
        "## Implementation Steps\n"
        "More noise.\n"
    )
    cleaned = clean_issue_markdown(raw, combined_agent_prompt="Do X then Y.")
    assert cleaned.startswith("# Heading\n\nReal requirement body.\n\nMore detail."), (
        "Cleanup must keep the requirements and the text after the IDE link."
    )
    assert "Import In IDE" not in cleaned, "Traycer IDE links must be stripped."
    assert "User Tips" not in cleaned, "CodeRabbit user tips must be stripped."
    assert "Implementation Steps" not in cleaned, (
        "CodeRabbit implementation steps tail must be replaced."
    )
    assert "### Detailed process\n\nDo X then Y." in cleaned, (
        "Combined prompt must replace stripped CodeRabbit boilerplate."
    )


def test_extract_roadmap_anchors_returns_deduplicated_dotted_anchors() -> None:
    """Dotted GIST roadmap anchors are extracted in first-seen order."""
    anchors = extract_roadmap_anchors(
        "Surface progress (4.2.1)",
        "Depends on 4.2.1 and 16.2.3, ignoring version v1.9.4 or 2026.12.11.",
    )
    assert anchors == ("4.2.1", "16.2.3"), (
        "Dotted roadmap anchors must deduplicate and skip version/date tokens."
    )


@pytest.mark.parametrize(
    ("opener", "closer"), [("```", "`````"), ("~~~", "~~~~"), ("````", "````")]
)
def test_closing_fence_matches_family_and_minimum_length(
    opener: str, closer: str
) -> None:
    """A longer closer ends the block; shorter and foreign runs stay in the body."""
    foreign = "~~~~~~" if opener.startswith("`") else "``````"
    body = f"before\n{opener[:-1]}\n{foreign}\nafter"
    markdown = (
        "<details>\n<summary>All AI agent prompts combined</summary>\n\n"
        f"{opener}text\n{body}\n{closer}\n</details>\n"
    )
    assert extract_combined_agent_prompt(markdown) == body, (
        "Close with the same character and at least the opening length."
    )


@pytest.mark.parametrize("opening", range(4))
@pytest.mark.parametrize("closing", range(4))
def test_fences_may_be_indented_independently(opening: int, closing: int) -> None:
    """Markdown allows up to three spaces, and strips the opening indent."""
    markdown = (
        "<details><summary>All AI agent prompts combined</summary>\n\n"
        f"{' ' * opening}```\n{' ' * opening}Ship it.\n{' ' * opening}  Now.\n"
        f"{' ' * closing}```\n</details>"
    )
    assert extract_combined_agent_prompt(markdown) == "Ship it.\n  Now.", (
        "Read the block and keep only the indentation inside it."
    )


@pytest.mark.parametrize("tag", ["</details>", "<details>"])
def test_quoted_details_tags_do_not_end_the_block(tag: str) -> None:
    """A tag inside a fence is text for the agent, not structure."""
    markdown = (
        "<details><summary>All AI agent prompts combined</summary>\n"
        f"```\nEmit `{tag}` here:\n{tag}\nDone.\n```\n</details>"
    )
    assert extract_combined_agent_prompt(markdown) == (
        f"Emit `{tag}` here:\n{tag}\nDone."
    ), "Keep the whole prompt."


@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_an_empty_block_ends_at_its_own_fence(fence: str) -> None:
    """An empty block before the prompt must not swallow the details tag."""
    prompt = (
        "<details><summary>All AI agent prompts combined</summary>\n\n"
        f"{fence}\nShip it.\n{fence}\n</details>"
    )
    assert extract_combined_agent_prompt(f"{fence}\n{fence}\n\n{prompt}") == (
        "Ship it."
    ), "Close the empty block, then read the prompt."


@settings(max_examples=40, deadline=None)
@given(
    prefix=st.text(
        alphabet=st.characters(
            blacklist_categories=("Cs",), blacklist_characters="<>`~"
        ),
        max_size=80,
    ),
    body=st.text(
        alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="`"),
        min_size=1,
        max_size=120,
    ).filter(lambda text: bool(text.strip())),
)
def test_extract_combined_prompt_round_trips_generated_fenced_bodies(
    prefix: str, body: str
) -> None:
    """Any fenced combined-prompt block extracts cleanly without raising."""
    markdown = (
        f"{prefix}\n<details>\n"
        "<summary>All AI agent prompts combined</summary>\n\n"
        f"```text\n{body}\n```\n</details>\n"
    )
    expected = body.replace("\r\n", "\n").replace("\r", "\n").strip()
    assert extract_combined_agent_prompt(markdown) == expected, (
        "Extractor must preserve normalized prompt body across generated Markdown."
    )


@pytest.mark.parametrize(
    "comments",
    [
        None,
        [],
        {"nodes": None},
        {"nodes": {}},
        {"nodes": [None, "text", {"body": "x"}]},
    ],
)
def test_malformed_comments_yield_no_rows_or_prompt(comments: object) -> None:
    """Skip a comment without an identity instead of failing the issue."""
    decoded = decode_graphql_comments({"comments": comments}, "2026-12-11T21:00:00Z")
    assert decoded == ([], None, None), "Keep the issue without its comments."


def test_sparse_comment_keeps_its_identity() -> None:
    """A deleted author or an empty body still leaves a readable comment."""
    now = "2026-12-11T21:00:00Z"
    node = {"id": "C_1", "author": None, "body": None}
    (row,), prompt, _ = decode_graphql_comments({"comments": {"nodes": [node]}}, now)
    assert (row.comment_node_id, row.author_login, row.body_markdown) == (
        "C_1",
        None,
        "",
    ), "Fill only what GitHub omitted."
    assert (row.created_at, prompt) == (now, None), "Date the row by its read."


def test_newest_coderabbit_comment_supplies_the_prompt() -> None:
    """Ignore other authors and keep the newest CodeRabbit prompt."""
    nodes = [
        {
            "id": identity,
            "author": {"login": login},
            "body": (
                "<details><summary>All AI agent prompts combined</summary>\n"
                f"```\n{text}\n```\n</details>"
            ),
        }
        for identity, login, text in (
            ("C_1", "coderabbitai", "Old plan."),
            ("C_2", "coderabbitai[bot]", "New plan."),
            ("C_3", "someone-else", "Untrusted plan."),
        )
    ]
    rows, prompt, source = decode_graphql_comments(
        {"comments": {"nodes": nodes}}, "2026-12-11T21:00:00Z"
    )
    assert (prompt, source) == ("New plan.", "C_2"), (
        "Only the newest CodeRabbit comment supplies the prompt."
    )
    assert [row.has_combined_agent_prompt for row in rows] == [True, True, False], (
        "Never mark another author's comment as an agent prompt."
    )


def test_clean_body_removes_source_details_without_duplicate_plan() -> None:
    """A combined prompt embedded in the issue body appears only once."""
    body = (
        "# Issue heading\n\nRequirement.\n\n"
        "<details><summary>All AI agent prompts combined</summary>\n"
        "```text\nDo one thing.\n```\n</details>\n"
    )
    plan = extract_combined_agent_prompt(body)
    cleaned = clean_issue_markdown(body, combined_agent_prompt=plan)
    assert cleaned.count("Do one thing.") == 1, "Keep one copy of the plan."
    assert "<details>" not in cleaned, "Remove source disclosure markup."
    assert "### Detailed process\n\nDo one thing." in cleaned, "Label the plan."


def test_issue_body_plan_is_used_only_without_a_newer_comment_plan() -> None:
    """Prefer a qualifying separate comment, then the issue body's own plan."""
    issue: dict[str, object] = {
        "body": (
            "<details><summary>Prompt to implement full plan</summary>\n"
            "```\nBody plan.\n```\n</details>"
        )
    }
    assert choose_combined_prompt(str(issue["body"]), None) == "Body plan.", (
        "Use body fallback."
    )
    assert (
        choose_combined_prompt(str(issue["body"]), "Comment plan.") == "Comment plan."
    ), "Prefer a newer separate comment."


def test_clean_body_preserves_fenced_whitespace_and_marker_text() -> None:
    """Normalize outside fences without altering code or treating it as boilerplate."""
    fenced = "```python\nx = 1\n\n\n## Implementation Steps\n  y = 2\n```"
    cleaned = clean_issue_markdown(f"Intro.\n\n\n\n{fenced}\n\n\nOutside.\n")
    assert cleaned == f"Intro.\n\n{fenced}\n\nOutside.", (
        "Keep fenced whitespace and normalize outside it."
    )


def test_clean_body_omits_source_chrome_but_keeps_fallback() -> None:
    """Discard only known control markup from a raw issue body."""
    body = (
        "Requirement.\n\n"
        '<div class="js-render-enrichment-target">Rendered graph</div>\n'
        '<div class="zeroclipboard-container">Copy control</div>\n'
        '<div class="markdown-alert markdown-alert-tip">'
        "For best results, initiate chat on the files or code changes."
        "</div>\n"
        "Fallback source stays.\n"
    )
    cleaned = clean_issue_markdown(body)
    assert cleaned == "Requirement.\n\nFallback source stays.", (
        "Remove known control chrome while retaining the source fallback."
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("<pre><code>One &amp; two.</code></pre>", "One & two."),
        ("<pre>Plain text.</pre>", "Plain text."),
        (
            '<clipboard-copy value="Copy &amp; paste."></clipboard-copy>',
            "Copy & paste.",
        ),
    ],
)
def test_combined_plan_accepts_preformatted_and_clipboard_fallback(
    source: str, expected: str
) -> None:
    """Match the userscript's pre-code, pre, then clipboard fallback order."""
    details = (
        f"<details><summary>Prompt to implement full plan</summary>{source}</details>"
    )
    assert extract_combined_agent_prompt(details) == expected, (
        "Decode preformatted text."
    )


def test_first_usable_combined_details_follows_source_order() -> None:
    """An outer qualifying details block precedes its nested child in the DOM."""
    body = (
        "<details><summary>All AI agent prompts combined</summary>\n"
        "```\nOuter first.\n```\n"
        "<details><summary>Prompt to implement full plan</summary>\n"
        "```\nNested later.\n```\n</details>\n</details>"
    )
    assert extract_combined_agent_prompt(body) == "Outer first.", (
        "Choose the first qualifying details block in source order."
    )


@given(
    anchors=st.lists(
        st.tuples(
            st.integers(min_value=1, max_value=99),
            st.integers(min_value=0, max_value=99),
            st.integers(min_value=0, max_value=99),
        ),
        min_size=1,
        max_size=20,
    )
)
def test_generated_roadmap_anchors_keep_first_seen_order(
    anchors: list[tuple[int, int, int]],
) -> None:
    """Repeated task references collapse without changing their first appearance."""
    labels = [f"{goal}.{step}.{task}" for goal, step, task in anchors]
    found = extract_roadmap_anchors(
        *(f"Task ({label}) and {label}." for label in labels)
    )
    assert found == tuple(dict.fromkeys(labels)), (
        "Dotted roadmap anchors must round trip in first-seen order."
    )


def test_combined_prompt_ignores_fences_outside_matching_details_block() -> None:
    """An empty matching details block must not grab a fence from a later block."""
    markdown = (
        "<details><summary>All AI agent prompts combined</summary>\n"
        "No code block here.\n</details>\n"
        "<details><summary>Unrelated</summary>\n"
        "```text\nWrong prompt\n```\n</details>"
    )
    assert extract_combined_agent_prompt(markdown) is None, (
        "Fences outside the matching details block must be ignored."
    )
