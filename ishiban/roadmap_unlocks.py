"""Rank open prerequisites using the three dependency outlooks in the viewer."""

import collections
import dataclasses as dc
import typing as typ

MAX_GRAPH_EDGES = 8192
MAX_PORTFOLIO_TASKS = 8192
_MAX_TRAVERSAL_WORK = 16_777_216


def portfolio_edge_limit(task_count: int) -> int:
    """Keep the worst-case traversal budget when groups expand into edges.

    Returns
    -------
    int
        With 1,024 open tasks, at most 16,384 edges can be traced from
        every possible root within the original portfolio work budget.
    """
    return _MAX_TRAVERSAL_WORK // max(1, task_count)


class EdgeLimitError(ValueError):
    """The combined dependency count exceeds the ranking budget."""


type Outlook = typ.Literal["Immediate", "Ambitious", "Ikarean"]


@dc.dataclass(frozen=True, slots=True)
class OpenTask:
    """One qualified task and its outstanding prerequisites."""

    identity: str
    waiting: frozenset[str]
    unverified: bool


def _children(tasks: list[OpenTask]) -> dict[str, list[str]]:
    """Exclude cycles, missing prerequisites and unverified chains.

    Returns
    -------
    dict
        Children in source order for each provably resolvable task.
    """
    pending = {
        task.identity: len(task.waiting) for task in tasks if not task.unverified
    }
    edges = _dependency_edges(tasks)
    ready = [name for name, count in pending.items() if count == 0]
    frontier = collections.deque(ready)
    while frontier:
        parent = frontier.popleft()
        for child in edges[parent]:
            _advance_ready(child, pending, ready, frontier)
    return _resolved_children(edges, pending, ready)


def _dependency_edges(tasks: list[OpenTask]) -> dict[str, list[str]]:
    """Group eligible tasks by each prerequisite they wait on.

    Returns
    -------
    dict[str, list[str]]
        Children keyed by each prerequisite, preserving source order.
    """
    edges: dict[str, list[str]] = collections.defaultdict(list)
    for task in tasks:
        if task.unverified:
            continue
        for parent in task.waiting:
            edges[parent].append(task.identity)
    return edges


def _advance_ready(
    child: str,
    pending: dict[str, int],
    ready: list[str],
    frontier: collections.deque[str],
) -> None:
    """Mark one child ready after its final known prerequisite arrives."""
    pending[child] -= 1
    if pending[child] == 0:
        ready.append(child)
        frontier.append(child)


def _resolved_children(
    edges: dict[str, list[str]], pending: dict[str, int], ready: list[str]
) -> dict[str, list[str]]:
    """Keep only edges whose child became ready in the topological walk.

    Returns
    -------
    dict[str, list[str]]
        Children for tasks left in the resolved topological order.
    """
    return {
        name: [child for child in edges[name] if not pending[child]] for name in ready
    }


@dc.dataclass(slots=True)
class Impact:
    """Separate guaranteed work from work conditional on external gates."""

    immediate: list[str] = dc.field(default_factory=list)
    later: list[str] = dc.field(default_factory=list)
    shared: list[dict[str, object]] = dc.field(default_factory=list)
    score: float = 0

    def record(
        self, name: str, credit: float, *, direct: bool, outlook: Outlook
    ) -> None:
        """Award conditional credit only in the most optimistic outlook."""
        if credit < 1:
            self._record_shared(name, credit, outlook)
            return
        self._record_complete(name, direct=direct, outlook=outlook)

    def _record_shared(self, name: str, credit: float, outlook: Outlook) -> None:
        """Record conditional work and credit only in the Ikarean outlook."""
        self.shared.append({"id": name, "credit": credit})
        if outlook == "Ikarean":
            self.score += credit

    def _record_complete(self, name: str, *, direct: bool, outlook: Outlook) -> None:
        """Record full-credit work as direct or later unlocks."""
        if direct:
            self.immediate.append(name)
            self.score += 1
            return
        self.later.append(name)
        if outlook != "Immediate":
            self.score += 1


def _descendants(root: str, edges: dict[str, list[str]]) -> set[str]:
    """Walk each reachable task once, including diamond joins.

    Returns
    -------
    set
        The subgraph influenced by completing this root.
    """
    seen = {root}
    queue = collections.deque([root])
    while queue:
        parent = queue.popleft()
        for child in edges[parent]:
            if child not in seen:
                seen.add(child)
                queue.append(child)
    return seen


def _trace(
    root: str,
    edges: dict[str, list[str]],
    waiting: dict[str, frozenset[str]],
    outlook: Outlook,
) -> Impact:
    """Propagate the weakest incoming credit after every local gate arrives.

    Returns
    -------
    Impact
        Each external prerequisite halves the credit inherited at its join.
    """
    reachable = _descendants(root, edges)
    remaining = {name: len(waiting[name] & reachable) for name in reachable}
    weights = dict.fromkeys(reachable, 1.0)
    result = Impact()
    queue = collections.deque([root])
    while queue:
        parent = queue.popleft()
        for child in edges[parent]:
            remaining[child] -= 1
            weights[child] = min(weights[child], weights[parent])
            if remaining[child]:
                continue
            weights[child] *= 0.5 ** len(waiting[child] - reachable)
            queue.append(child)
            result.record(child, weights[child], direct=parent == root, outlook=outlook)
    return result


class Ranking(typ.TypedDict):
    """Share typed score and leader records across both ranking operations."""

    scores: dict[str, Impact]
    leaders: list[tuple[str, Impact]]
    outlook: Outlook


def _validated_dependencies(
    tasks: list[OpenTask], edge_limit: int
) -> dict[str, frozenset[str]]:
    """Bound work before tracing the same graph from multiple roots.

    Returns
    -------
    dict
        One waiting set per unique qualified task identity.

    Raises
    ------
    EdgeLimitError
        When dependencies exceed the chosen traversal budget.
    ValueError
        When identities repeat.
    """
    if sum(len(task.waiting) for task in tasks) > edge_limit:
        message = "Too many roadmap dependency edges."
        raise EdgeLimitError(message)
    waiting = {task.identity: task.waiting for task in tasks}
    if len(waiting) != len(tasks):
        raise ValueError
    return waiting


def rank_unlocks(
    tasks: list[OpenTask], outlook: Outlook, *, edge_limit: int = MAX_GRAPH_EDGES
) -> Ranking:
    """Score every available task and list the five best positive results.

    Returns
    -------
    Ranking
        For example, a single remaining prerequisite earns one immediate unlock.
    """
    waiting = _validated_dependencies(tasks, edge_limit)
    edges = _children(tasks)
    scores = {
        name: _trace(name, edges, waiting, outlook)
        for name in edges
        if not waiting[name]
    }
    ranked = sorted(
        (key for key, value in scores.items() if value.score > 0),
        key=lambda name: (-scores[name].score, name),
    )
    return {
        "scores": scores,
        "leaders": [(name, scores[name]) for name in ranked[:5]],
        "outlook": outlook,
    }
