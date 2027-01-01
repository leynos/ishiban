"""Test the standing of a roadmap, and its translation for the picker."""

import dataclasses as dc
import decimal
import itertools
import typing as typ

import msgspec
import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.roadmap_picker import decode_publication, picker_fields
from ishiban.roadmap_summary import (
    ExternalSelector,
    Publication,
    RoadmapGraph,
    RoadmapNode,
    RoadmapStanding,
    RoadmapVertex,
    summarize_roadmap,
)

_GATE = {"project": "Weaver", "start": "2.1"}


def _summary(export: str | None, fallback: str | None = None) -> dict[str, object]:
    """Decode and summarize a stored export, as the cache reader does.

    Returns
    -------
    dict
        The picker fields for one repository.
    """
    return picker_fields(decode_publication(export), fallback)


def _export(*tasks: dict[str, object]) -> str:
    """Encode one single-step roadmap as Mapsplice stores it.

    Returns
    -------
    str
        JSON with one phase, ``1``, and one step, ``1.1``.
    """
    step = {"number": "1.1", "tasks": tasks}
    phase = {"number": "1", "steps": [step]}
    return msgspec.json.encode({"phases": [phase]}).decode()


def _task(number: str, *requires: str, **fields: object) -> dict[str, object]:
    """Describe an open task.

    Returns
    -------
    dict
        For example, ``_task("1.1.2", "1.1.1")`` requires ``1.1.1``.
    """
    return {"number": number, "state": "open", "requires": requires, **fields}


def test_a_standing_needs_no_export_or_browser_format() -> None:
    """Judge plain values, where a checked detail satisfies its consumer."""
    gate = ExternalSelector("Weaver", "2.1")
    detail = RoadmapNode("1.1.1.1", "done")
    tasks = (
        RoadmapNode("1.1.1", details=(detail,)),
        RoadmapNode("1.1.2", requires=("1.1.1.1",)),
        RoadmapNode("1.1.3", requires=("1.1.1",)),
        RoadmapNode("1.1.4", "done"),
        RoadmapNode("1.1.5", external_requires=(gate,)),
    )
    phase = RoadmapNode("1", steps=(RoadmapNode("1.1", tasks=tasks),))
    members = tuple(f"1.1.{index}" for index in range(1, 6))
    graph = RoadmapGraph(
        groups={"1": members, "1.1": members},
        tasks=(
            RoadmapVertex("1.1.1", "open", (), ()),
            RoadmapVertex("1.1.2", "open", (), ()),
            RoadmapVertex("1.1.3", "open", ("1.1.1",), ()),
            RoadmapVertex("1.1.4", "done", (), ()),
            RoadmapVertex("1.1.5", "open", (), (gate,)),
        ),
    )
    ready = ("1.1.1", "1.1.2")
    standing, dependencies = summarize_roadmap(Publication((phase,)))
    assert dependencies == graph, "Keep unmet prerequisites in source order."
    assert standing == RoadmapStanding(
        done=1, total=5, ready=ready, is_unverified=True
    ), "Only unblocked local tasks are ready."


def test_external_requirements_reach_the_graph_and_withhold_readiness() -> None:
    """Keep each selector's endpoints and leave its task unverified."""
    ranged = {"project": "OrthoConfig", "start": "3.1", "end": "3.4", "title": "x"}
    summary = _summary(
        _export(_task("1.1.1", external_requires=[_GATE, ranged]), _task("1.1.2"))
    )
    assert summary["roadmapReady"] == ["1.1.2"], "An external gate is not ready."
    assert summary["roadmapUnverified"] is True, "The picker cannot check a gate."
    graph = typ.cast("dict[str, list[dict[str, object]]]", summary["roadmapGraph"])
    first, second = (task["external_requires"] for task in graph["tasks"])
    endpoints = {name: ranged[name] for name in ("project", "start", "end")}
    assert first == [{**_GATE, "end": None}, endpoints], "Drop everything else."
    assert second == [], "A local task has no external gate."


def test_a_local_blocker_hides_an_external_one() -> None:
    """Report unverified evidence only where it alone decides readiness."""
    summary = _summary(
        _export(_task("1.1.1"), _task("1.1.2", "1.1.1", external_requires=[_GATE]))
    )
    assert summary["roadmapReady"] == ["1.1.1"], "Only the first task can start."
    assert summary["roadmapUnverified"] is False, "The local blocker is certain."


@pytest.mark.parametrize(
    "export", [None, "", "not json", "{}", '{"phases": [{"steps": 1}]}']
)
def test_an_undecodable_export_falls_back_to_the_cached_label(
    export: str | None,
) -> None:
    """Publish no anchors without readable evidence."""
    assert _summary(export, "Unavailable") == {
        "roadmapProgress": "Unavailable",
        "roadmapReady": [],
    }, "Only the fallback label is known."


@pytest.mark.parametrize(
    "selector", [{"project": "Weaver"}, {"project": "Weaver", "start": 2}, "Weaver 2.1"]
)
def test_a_malformed_selector_falls_back_to_the_cached_label(selector: object) -> None:
    """Refuse the whole export, because a dropped gate would look like readiness."""
    summary = _summary(
        _export(_task("1.1.1", external_requires=[selector])), "Unavailable"
    )
    assert summary == {"roadmapProgress": "Unavailable", "roadmapReady": []}, (
        "A malformed gate must not publish a graph."
    )


@pytest.mark.parametrize(
    "task",
    [
        pytest.param({"number": "2.1", "state": "paused"}, id="state"),
        pytest.param({"number": "2.x", "state": "open"}, id="number"),
        pytest.param(_task("1.1.1", "soon"), id="requirement"),
        pytest.param(
            _task("1.1.1", external_requires=[{"project": "Weaver", "start": "x"}]),
            id="selector",
        ),
        pytest.param(_task("1.1.1", details=[{"state": "paused"}]), id="detail"),
    ],
)
def test_a_value_that_the_browser_rejects_never_leaves_the_server(
    task: dict[str, object],
) -> None:
    """One malformed task must not hide every other project in the picker."""
    assert _summary(_export(_task("1.1.2"), task), "Unavailable") == {
        "roadmapProgress": "Unavailable",
        "roadmapReady": [],
    }, "Fall back to the label for this project alone."


@dc.dataclass(frozen=True, slots=True)
class _Drawn:
    """One generated task and the number of the step that holds it."""

    number: str
    state: str
    requires: list[str]
    external_requires: list[dict[str, str]]


@st.composite
def _roadmaps(draw: st.DrawFn) -> dict[str, dict[str, list[_Drawn]]]:
    """Generate phases, steps and tasks whose requirements name any of them.

    Returns
    -------
    dict
        Phase number to step number to tasks; groups may be empty.
    """
    shape = draw(
        st.lists(st.lists(st.integers(0, 3), max_size=3), min_size=1, max_size=3)
    )
    anchors = ["9.9.9"]
    for p, steps in enumerate(shape, 1):
        anchors.append(f"{p}")
        for s, count in enumerate(steps, 1):
            anchors.append(f"{p}.{s}")
            anchors += [f"{p}.{s}.{t}" for t in range(1, count + 1)]
    requires = st.lists(st.sampled_from(anchors), max_size=2)

    def task(number: str) -> _Drawn:
        """Draw the state and requirements of one task.

        Returns
        -------
        _Drawn
            For example, a done task with one external gate.
        """
        return _Drawn(
            number,
            draw(st.sampled_from(["open", "done"])),
            draw(requires),
            draw(st.sampled_from([[], [_GATE]])),
        )

    return {
        f"{p}": {
            f"{p}.{s}": [task(f"{p}.{s}.{t}") for t in range(1, count + 1)]
            for s, count in enumerate(steps, 1)
        }
        for p, steps in enumerate(shape, 1)
    }


def _encode(roadmap: dict[str, dict[str, list[_Drawn]]]) -> str:
    """Store a generated roadmap in the exporter's shape.

    Returns
    -------
    str
        Export JSON.
    """
    phases = [
        {
            "number": phase,
            "steps": [
                {"number": step, "tasks": [dc.asdict(task) for task in tasks]}
                for step, tasks in steps.items()
            ],
        }
        for phase, steps in roadmap.items()
    ]
    return msgspec.json.encode({"phases": phases}).decode()


def _grouped(roadmap: dict[str, dict[str, list[_Drawn]]]) -> dict[str, list[_Drawn]]:
    """List the tasks under each step and phase.

    Returns
    -------
    dict
        For example, both ``1.1`` and ``1`` name the task ``1.1.1``.
    """
    steps = {step: tasks for phase in roadmap.values() for step, tasks in phase.items()}
    phases = {
        number: list(itertools.chain.from_iterable(phase.values()))
        for number, phase in roadmap.items()
    }
    return steps | phases


def _completed(groups: dict[str, list[_Drawn]]) -> set[str]:
    """Name the tasks that are done, and the groups that hold no other task.

    Returns
    -------
    set[str]
        Every number that satisfies a requirement; an empty group never does.
    """
    done = {t.number for tasks in groups.values() for t in tasks if t.state == "done"}
    return done | {
        number
        for number, tasks in groups.items()
        if tasks and {task.number for task in tasks} <= done
    }


def _graph(
    groups: dict[str, list[_Drawn]], every: list[_Drawn], complete: set[str]
) -> dict[str, object]:
    """State the graph that carries only unmet requirements.

    Returns
    -------
    dict
        Group members and tasks, each gate with an explicit open end.
    """
    return {
        "groups": {
            number: [task.number for task in tasks] for number, tasks in groups.items()
        },
        "tasks": [
            {
                "number": task.number,
                "state": task.state,
                "requires": [n for n in task.requires if n not in complete],
                "external_requires": [
                    {**gate, "end": None} for gate in task.external_requires
                ],
            }
            for task in every
        ],
    }


def _expected(roadmap: dict[str, dict[str, list[_Drawn]]]) -> dict[str, object]:
    """State the picker rules independently of the implementation.

    Returns
    -------
    dict
        The summary that the generated roadmap must produce.
    """
    groups = _grouped(roadmap)
    complete = _completed(groups)
    every = [task for phase in roadmap for task in groups[phase]]
    done = sum(task.state == "done" for task in every)
    unblocked = [
        task
        for task in every
        if task.state == "open" and set(task.requires) <= complete
    ]
    share = decimal.Decimal(100 * done) / max(len(every), 1)
    percent = share.quantize(decimal.Decimal(1), rounding=decimal.ROUND_HALF_UP)
    return {
        "roadmapProgress": f"{done}/{len(every)} · {percent}%",
        "roadmapReady": [t.number for t in unblocked if not t.external_requires],
        "roadmapUnverified": any(t.external_requires for t in unblocked),
        "roadmapGraph": _graph(groups, every, complete),
    }


@given(roadmap=_roadmaps())
def test_the_summary_follows_the_readiness_rules(
    roadmap: dict[str, dict[str, list[_Drawn]]],
) -> None:
    """Only open, satisfied, local tasks are ready, and progress counts done ones."""
    assert _summary(_encode(roadmap)) == _expected(roadmap), "Picker rules differ."
