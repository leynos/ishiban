"""Keep MCP issue prompts byte-for-byte aligned with the browser fixtures."""

import json
import pathlib
import typing as typ

import pytest

from ishiban.mcp_composer_prompts import compose_issue_prompt
from ishiban.mcp_composer_support import InvalidRequestError

_FIXTURES = pathlib.Path(__file__).parent / "fixtures"
_CASES = json.loads((_FIXTURES / "issue-codex-cases.json").read_text())


@pytest.mark.parametrize("case", _CASES, ids=[item["name"] for item in _CASES])
def test_mcp_matches_browser_issue_prompt(case: dict[str, object]) -> None:
    """Compare every independent control and both all-control prompts."""
    result = compose_issue_prompt(typ.cast("dict[str, object]", case["options"]))
    assert result["prompt"] == (_FIXTURES / str(case["expectedFile"])).read_text(), (
        "MCP and browser must render the same copyable instruction text."
    )


@pytest.mark.parametrize(
    "change",
    [
        {"verb": "ship"},
        {"execPlan": 1},
        {
            "basePr": {
                "repository": "other/repo",
                "number": 42,
                "title": "X",
                "headRef": "main",
                "state": "open",
            }
        },
        {
            "basePr": {
                "repository": "leynos/ishiban",
                "number": 42,
                "title": "X",
                "headRef": "main",
                "state": "closed",
            }
        },
        {
            "basePr": {
                "repository": "leynos/ishiban",
                "number": 42,
                "title": "X",
                "headRef": "bad`ref",
                "state": "open",
            }
        },
    ],
)
def test_mcp_rejects_invalid_controls(change: dict[str, object]) -> None:
    """Reject unknown verbs and stale, foreign or unsafe PR selections."""
    default = typ.cast("dict[str, object]", _CASES[0]["options"])
    with pytest.raises(InvalidRequestError):
        compose_issue_prompt({**default, **change})


def test_long_title_keeps_a_bounded_branch_and_the_complete_session_title() -> None:
    """Cap only the ASCII slug and drop a separator at the trim point."""
    options = _CASES[0]["options"]
    stem = "x" * 69
    title = f"{stem} " + "y" * 200
    issue = {**options["issues"][0], "title": title}
    prompt = str(compose_issue_prompt({**options, "issues": [issue]})["prompt"])
    assert f"Work branch: issue-42-{stem}\n" in prompt, "Trim the trailing hyphen."
    assert f"{title} (#42)" in prompt, "Keep the session title intact."
