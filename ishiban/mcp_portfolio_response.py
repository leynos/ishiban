"""Render bounded JSON-compatible portfolio score responses."""

import dataclasses as dc
import typing as typ

import msgspec

if typ.TYPE_CHECKING:
    from ishiban.mcp_contract import Frame
    from ishiban.roadmap_unlocks import Impact, OpenTask, Outlook, Ranking

MAX_OUTPUT_BYTES = 1_048_576


@dc.dataclass(frozen=True, slots=True)
class PortfolioResult:
    """Response fields shared by exact size measurement and rendering."""

    workspace: str
    repository: str
    revision: str
    outlook: Outlook
    coverage: int
    tasks: list[OpenTask]
    scored: Ranking


def encoded_result_size(
    result: PortfolioResult, *, limit: int = MAX_OUTPUT_BYTES
) -> int:
    """Measure exact compact JSON size without building the full response.

    Returns
    -------
    int
        Exact size within the requested bound, or a value above it.
    """
    fields = (
        ("workspaceId", len(msgspec.json.encode(result.workspace))),
        ("repository", len(msgspec.json.encode(result.repository))),
        ("revision", len(msgspec.json.encode(result.revision))),
        ("outlook", len(msgspec.json.encode(result.outlook))),
        ("coverage", len(msgspec.json.encode(result.coverage))),
        ("scores", _scores_size(result.scored["scores"], limit)),
        ("leaders", _leaders_size(result.scored["leaders"])),
        ("unverifiedTasks", _unverified_size(result.tasks)),
    )
    size = 2
    for index, (key, value_size) in enumerate(fields):
        size += len(msgspec.json.encode(key)) + 1 + value_size + bool(index)
    return size


def result_frame(result: PortfolioResult) -> Frame:
    """Build one serializable response after its exact size has been checked.

    Returns
    -------
    Frame
        MCP response with scores, leaders, coverage and unverified tasks.
    """
    scores = result.scored["scores"]
    leaders = result.scored["leaders"]
    return {
        "workspaceId": result.workspace,
        "repository": result.repository,
        "revision": result.revision,
        "outlook": result.outlook,
        "coverage": result.coverage,
        "scores": {name: dc.asdict(value) for name, value in scores.items()},
        "leaders": [{"id": name, **dc.asdict(value)} for name, value in leaders],
        "unverifiedTasks": [task.identity for task in result.tasks if task.unverified],
    }


def _scores_size(scores: dict[str, Impact], limit: int) -> int:
    """Measure each score object separately and stop beyond one output limit.

    Returns
    -------
    int
        Exact score-map size unless it already exceeds the supplied limit.
    """
    size = 2
    for index, (identity, impact) in enumerate(scores.items()):
        encoded = msgspec.json.encode(dc.asdict(impact))
        size += len(msgspec.json.encode(identity)) + 1 + len(encoded) + bool(index)
        if size > limit:
            return size
    return size


def _leaders_size(leaders: list[tuple[str, Impact]]) -> int:
    """Measure the small leader array one record at a time.

    Returns
    -------
    int
        Exact compact JSON byte count for the leader array.
    """
    size = 2
    for index, (identity, impact) in enumerate(leaders):
        value = {"id": identity, **dc.asdict(impact)}
        size += len(msgspec.json.encode(value)) + bool(index)
    return size


def _unverified_size(tasks: list[OpenTask]) -> int:
    """Measure unverified identities without building a second task list.

    Returns
    -------
    int
        Exact compact JSON byte count for the unverified task array.
    """
    size = 2
    count = 0
    for task in tasks:
        if task.unverified:
            size += len(msgspec.json.encode(task.identity)) + bool(count)
            count += 1
    return size
