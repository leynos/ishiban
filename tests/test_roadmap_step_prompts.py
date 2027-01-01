"""Render full-step prompt facts through the existing bounded template bank."""

import typing as typ

import pytest

from tests.roadmap_prompt_support import prompt_client

if typ.TYPE_CHECKING:
    import pathlib

_URL = "/api/v1/roadmap-prompts?repo=team/project"
_FIRST_TASK = {
    "number": "2.2.1",
    "text": "Check",
    "block": "- [x] 2.2.1 Check",
    "checked": True,
    "path": "docs/roadmap.md",
    "sections": [],
}
_STEP = {
    "number": "2.2",
    "title": "Release",
    "question": "Can this ship?",
    "phaseNumber": "2",
    "phaseTitle": "Delivery",
    "markdown": (
        "## 2. Delivery\nPhase notes\n\n### 2.2. Release\n"
        "- [x] 2.2.1 Check\n- [ ] 2.2.2 Ship"
    ),
    "path": "docs/roadmap.md",
    "tasks": [
        _FIRST_TASK,
        {
            "number": "2.2.2",
            "text": "Ship",
            "block": "- [ ] 2.2.2 Ship\n  - Requires 2.2.1",
            "checked": False,
            "path": "docs/roadmap.md",
            "sections": [],
        },
    ],
}


@pytest.mark.asyncio
async def test_step_template_iterates_every_task_and_keeps_source(
    tmp_path: pathlib.Path,
) -> None:
    """Render mixed completion and source Markdown without mutating settings."""
    async with prompt_client(tmp_path) as client:
        response = await client.post(
            _URL,
            json={
                "source": (
                    "Step {{ step.number }}: {{ step.title }}\n"
                    "{% for item in tasks %}{{ item.block }}\n{% endfor %}\n"
                    "{{ roadmap_excerpt }}"
                ),
                "options": "",
                "references": None,
                "step": _STEP,
            },
        )
        assert response.status_code == 200, "Render a mixed step."
        prompt = response.json["prompt"]
        assert prompt.startswith(
            "Step 2.2: Release\n- [x] 2.2.1 Check\n"
            "- [ ] 2.2.2 Ship\n  - Requires 2.2.1\n"
        ), "Render both task blocks in source order before the separate excerpt."
        assert _STEP["markdown"] in prompt, "Preserve the full source excerpt."
        assert response.json["branch"].startswith("2-2-release"), (
            "Derive the branch from the step."
        )
    assert not (tmp_path / "projects").exists(), (
        "Preview must leave profiles untouched."
    )


@pytest.mark.asyncio
async def test_step_preview_explains_task_template_and_accepts_empty_step(
    tmp_path: pathlib.Path,
) -> None:
    """Do not silently render task-only variables or reject an empty step."""
    async with prompt_client(tmp_path) as client:
        bad = await client.post(
            _URL,
            json={
                "source": "{{ task.number }}",
                "options": "",
                "references": None,
                "step": _STEP,
            },
        )
        assert bad.status_code == 400, "Reject task-only templates."
        assert "task template" in bad.json["description"], (
            "Explain the incompatible template."
        )
        empty = await client.post(
            _URL,
            json={
                "source": "{{ step.number }}: {{ tasks|sentence_join }}",
                "options": "",
                "references": None,
                "step": {**_STEP, "tasks": []},
            },
        )
        assert empty.status_code == 200, "Allow a step with no tasks."
        both = await client.post(
            _URL,
            json={
                "source": "{{ step.number }}",
                "options": "",
                "references": None,
                "step": _STEP,
                "task": _FIRST_TASK,
            },
        )
        assert both.status_code == 400, "Reject competing preview targets."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("number", "status"),
    [("2.3.1", 400), ("2.2." + "1" * 60, 200), ("2.2." + "1" * 61, 400)],
    ids=["foreign-step", "64-characters", "65-characters"],
)
async def test_step_task_number_matches_parent_and_size_limit(
    tmp_path: pathlib.Path, number: str, status: int
) -> None:
    """Apply the standalone task number limit inside a step too."""
    task = {**_FIRST_TASK, "number": number}
    async with prompt_client(tmp_path) as client:
        response = await client.post(
            _URL,
            json={
                "source": "{{ step.number }}",
                "options": "",
                "references": None,
                "step": {**_STEP, "tasks": [task]},
            },
        )
        assert response.status_code == status, "Check both task length and parent."


@pytest.mark.asyncio
async def test_starter_step_template_renders_from_the_existing_bank(
    tmp_path: pathlib.Path,
) -> None:
    """The discoverable starter example iterates complete task blocks."""
    async with prompt_client(tmp_path) as client:
        bank = (await client.get(_URL)).json
        source = bank["templates"]["Step overview"]
        result = await client.post(
            _URL,
            json={
                "source": source,
                "template": "Step overview",
                "options": bank["options"],
                "references": bank["references"],
                "step": _STEP,
            },
        )
        assert result.status_code == 200, "Render the starter template."
        assert "Task source blocks, in roadmap order:" in result.json["prompt"], (
            "Include the task source section."
        )
        assert "- [x] 2.2.1 Check" in result.json["prompt"], (
            "Include completed tasks in the example."
        )


@pytest.mark.asyncio
async def test_step_rejects_a_foreign_phase(tmp_path: pathlib.Path) -> None:
    """Reject a phase mismatch even when all task numbers match their step."""
    async with prompt_client(tmp_path) as client:
        response = await client.post(
            _URL,
            json={
                "source": "{{ step.number }}",
                "options": "",
                "references": None,
                "step": {**_STEP, "phaseNumber": "3"},
            },
        )
    assert response.status_code == 400, "Reject step 2.2 under phase 3."
    assert response.json["description"] == "Step does not belong to phase.", (
        "Report the step-to-phase mismatch."
    )


def _step_at_limit(field: str, extra: int) -> dict[str, object]:
    """Exercise one step limit without exceeding the enclosing request budget.

    Returns
    -------
    dict[str, object]
        A step at its limit or one byte or task beyond it.
    """
    if field == "count":
        tasks = [
            {**_FIRST_TASK, "number": f"2.2.{i}", "block": f"- [x] 2.2.{i} Check"}
            for i in range(1, 257 + extra)
        ]
        return {**_STEP, "tasks": tasks}
    # Each half is 64 KiB in UTF-8. Counting characters would admit both cases.
    half = "é" * 32768
    if field == "markdown":
        return {**_STEP, "markdown": half + half + "x" * extra}
    return {
        **_STEP,
        "tasks": [
            {**_FIRST_TASK, "block": half},
            {**_FIRST_TASK, "number": "2.2.2", "block": half + "x" * extra},
        ],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["count", "markdown", "combined-blocks"])
@pytest.mark.parametrize(("extra", "status"), [(0, 200), (1, 400)])
async def test_step_preview_source_limits(
    tmp_path: pathlib.Path, field: str, extra: int, status: int
) -> None:
    """A short template isolates input limits from the rendered output cap."""
    async with prompt_client(tmp_path) as client:
        response = await client.post(
            _URL,
            json={
                "source": "{{ step.number }}",
                "options": "",
                "references": None,
                "step": _step_at_limit(field, extra),
            },
        )
    assert response.status_code == status, f"Check the inclusive {field} limit."
    if extra:
        assert (
            response.json["description"] == "Step source exceeds the prompt limit."
        ), "The step limit must reject the source before rendering."
