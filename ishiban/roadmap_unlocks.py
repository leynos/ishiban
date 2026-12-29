"""Rank open prerequisites using the three dependency outlooks in the viewer."""

import collections
import dataclasses as dc
import typing as typ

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
    edges: dict[str, list[str]] = collections.defaultdict(list)
    pending = {
        task.identity: len(task.waiting) for task in tasks if not task.unverified
    }
    for task in tasks:
        if not task.unverified:
            for parent in task.waiting:
                edges[parent].append(task.identity)
    ready = [name for name, count in pending.items() if count == 0]
    frontier = collections.deque(ready)
    while frontier:
        parent = frontier.popleft()
        for child in edges[parent]:
            pending[child] -= 1
            if not pending[child]:
                ready.append(child)
                frontier.append(child)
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
            self.shared.append({"id": name, "credit": credit})
            if outlook == "Ikarean":
                self.score += credit
        elif direct:
            self.immediate.append(name)
            self.score += 1
        else:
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


def rank_unlocks(tasks: list[OpenTask], outlook: Outlook) -> Ranking:
    """Score every available task and list the five best positive results.

    Returns
    -------
    Ranking
        For example, a single remaining prerequisite earns one immediate unlock.

    Raises
    ------
    ValueError
        When task identities are ambiguous.
    """
    waiting = {task.identity: task.waiting for task in tasks}
    if len(waiting) != len(tasks):
        raise ValueError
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
