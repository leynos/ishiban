/** @file Trace the work released by one completion across verified roadmap snapshots. */
import type {RoadmapGraph} from '../../studio-contracts';
import {openRange, type Snapshot} from './external';
import {binding} from './revision-rules';
import type {Index} from './model';

type Graph = typeof RoadmapGraph.Type;
type Task = Graph['tasks'][number];
export type Portfolio = ReadonlyMap<string, Graph>;
type Sources = Map<string, Snapshot<Task>>;
interface Vertex {
  id: string;
  waiting: Set<string>;
  unknown: boolean;
  children: Vertex[];
}
export const outlooks = ['Immediate', 'Ambitious', 'Ikarean'] as const;
export type Outlook = (typeof outlooks)[number];
export interface Impact {
  score: number;
  shared: {id: string; credit: number}[];
  immediate: string[];
  later: string[];
}

/** Preserve object identity between range endpoints and ordered tasks. */
function snapshot(graph: Graph): Snapshot<Task> {
  const tasks = graph.tasks;
  const byNumber = new Map(tasks.map((t) => [t.number, t]));
  const groups = new Map(tasks.map((t) => [t.number, [t]]));
  for (const [number, names] of Object.entries(graph.groups)) {
    const members = names.flatMap((n) => byNumber.get(n) ?? []);
    if (members.length === names.length) groups.set(number, members);
  }
  return {items: tasks, groups};
}

/** Replace the picker snapshot with the opened document and its selected upstream evidence. */
function active(index: Index): Graph {
  const tasks = index.tasks.map((task) => ({
    number: task.number,
    state: task.state,
    requires: task.requires.filter((n) => !index.complete(n)),
    external_requires: task.external_requires ?? []
  }));
  const groups = Object.fromEntries([...index.groups].map(([name, items]) => [name, items.map((t) => t.number)]));
  return {tasks, groups};
}

/** Collapse overlapping group and task requirements to one gate per task. */
function collect(vertex: Vertex, repository: string, tasks: readonly Task[] | undefined) {
  if (!tasks) {
    vertex.unknown = true;
    return;
  }
  for (const task of tasks) {
    if (task.state === 'open') vertex.waiting.add(`${repository}/${task.number}`);
  }
}

interface Context {
  sources: Sources;
  options: readonly string[];
  repository: string;
  index: Index;
  releases: readonly string[];
}

/** Only the viewed document can override the cached default with a selected upstream revision. */
function dependencies(context: Context, repository: string, source: Snapshot<Task>, task: Task) {
  const vertex: Vertex = {id: `${repository}/${task.number}`, waiting: new Set(), unknown: false, children: []};
  for (const required of task.requires) {
    const group = source.groups.get(required);
    collect(vertex, repository, group?.length ? group : undefined);
  }
  if (repository === context.repository) selectedRequirements(context, task, vertex);
  else cachedRequirements(context, repository, task, vertex);
  return vertex;
}

/** A release tag is immutable. Completing an open task on HEAD cannot change that tag. */
function selectedRequirements(context: Context, task: Task, vertex: Vertex) {
  const node = context.index.nodes.get(task.number);
  if (!node) return;
  const facts = context.index.facts(node);
  for (const [i, r] of task.external_requires.entries()) {
    const upstream = binding(r.project, {...context, isDemo: false});
    const fact = facts[i];
    if (fact?.state === 'met') continue;
    if (fact?.state !== 'blocked' || context.releases.includes(upstream)) {
      vertex.unknown = true;
      continue;
    }
    fact.open.forEach((open) => vertex.waiting.add(`${upstream}/${open.number}`));
  }
}

/** Other consumers use linked projects' cached default branches. */
function cachedRequirements(context: Context, repository: string, task: Task, vertex: Vertex) {
  for (const r of task.external_requires) {
    const upstream = binding(r.project, {repository, options: context.options, isDemo: false});
    const other = context.sources.get(upstream);
    collect(vertex, upstream, other && openRange(other, r.start, r.end ?? r.start));
  }
}

/** Only open tasks can contribute to future dependency chains. */
function vertices(context: Context) {
  const graph = new Map<string, Vertex>();
  for (const [repository, source] of context.sources) {
    for (const task of source.items) {
      if (task.state === 'done') continue;
      const vertex = dependencies(context, repository, source, task);
      graph.set(vertex.id, vertex);
    }
  }
  connect(graph);
  settle(graph);
  return graph;
}

/** A missing open prerequisite cannot be credited as a speculative outside gate. */
function connect(graph: Map<string, Vertex>) {
  for (const vertex of graph.values()) {
    for (const id of vertex.waiting) {
      const parent = graph.get(id);
      if (parent) parent.children.push(vertex);
      else vertex.unknown = true;
    }
  }
}

/** Trust a task only when its whole prerequisite chain is known and free of cycles. */
function settle(graph: ReadonlyMap<string, Vertex>) {
  // An unknown gate never opens, so its count can never reach zero.
  const pending = new Map([...graph.values()].map((v) => [v, v.unknown ? Number.POSITIVE_INFINITY : v.waiting.size]));
  const settled = [...graph.values()].filter((vertex) => pending.get(vertex) === 0);
  for (const parent of settled) {
    for (const child of parent.children) {
      const remaining = (pending.get(child) ?? 0) - 1;
      pending.set(child, remaining);
      if (remaining === 0) settled.push(child);
    }
  }
  const trusted = new Set(settled);
  for (const vertex of graph.values()) vertex.unknown = !trusted.has(vertex);
}

/** Ignore unknown gates, even in the most speculative outlook. */
function descendants(root: Vertex) {
  const reachable = new Map([[root.id, root]]);
  for (const parent of reachable.values()) {
    for (const child of parent.children) {
      if (!child.unknown) reachable.set(child.id, child);
    }
  }
  return reachable;
}

/** External gates halve credit. Joins inherit the least certain incoming branch. */
function gates(vertex: Vertex, reachable: ReadonlyMap<string, Vertex>) {
  let inside = 0;
  for (const parent of vertex.waiting) {
    if (reachable.has(parent)) inside++;
  }
  return {remaining: inside, discount: 0.5 ** (vertex.waiting.size - inside), credit: 1};
}

interface Visit {
  node: Vertex;
  credit: number;
}

/** Wait for every incoming branch before emitting a join exactly once. */
function propagation(root: Vertex) {
  const reachable = descendants(root);
  const pending = new Map<Vertex, ReturnType<typeof gates>>();
  return (parent: Visit, child: Vertex) => {
    if (child.unknown) return;
    const gate = pending.get(child) ?? gates(child, reachable);
    pending.set(child, gate);
    gate.credit = Math.min(gate.credit, parent.credit * gate.discount);
    gate.remaining--;
    if (gate.remaining === 0) return {node: child, credit: gate.credit};
  };
}

/** Immediate is the conservative default. The alternatives include conditional work. */
function rank(result: Impact, outlook: Outlook) {
  const direct = result.immediate.length;
  if (outlook === 'Immediate') return direct;
  const total = direct + result.later.length;
  if (outlook === 'Ambitious') return total;
  return total + result.shared.reduce((sum, t) => sum + t.credit, 0);
}

/** Count each descendant once, leaving circular waits unresolved. */
function trace(root: Vertex, outlook: Outlook): Impact {
  const advance = propagation(root);
  const queue = [{node: root, credit: 1}];
  const result: Impact = {immediate: [], later: [], shared: [], score: 0};
  for (const parent of queue) {
    for (const child of parent.node.children) {
      const next = advance(parent, child);
      if (!next) continue;
      queue.push(next);
      record(result, next, parent.node === root);
    }
  }
  result.score = rank(result, outlook);
  return result;
}

/** Keep shared work separate so it never appears as immediately available. */
function record(result: Impact, {node, credit}: Visit, immediate: boolean) {
  if (credit < 1) result.shared.push({id: node.id, credit});
  else if (immediate) result.immediate.push(node.id);
  else result.later.push(node.id);
}

/** Derive heat and the portfolio shortlist without following URLs or mutating source evidence.
 * @param scope Selected repository and accessible project names.
 * @param index Current local document, including upstream selections.
 * @param outlook Ranking rule, defaulting to the final outstanding prerequisite.
 * @param releases Upstreams pinned to an immutable release in this view.
 * @returns Verified immediate unlocks and conditional later work per open task.
 */
export function unlocks(
  scope: {repository: string; options: readonly string[]; portfolio?: Portfolio},
  index: Index,
  outlook: Outlook = 'Immediate',
  releases: readonly string[] = []
) {
  const sources: Sources = new Map();
  for (const [name, graph] of scope.portfolio ?? []) sources.set(name, snapshot(graph));
  sources.set(scope.repository, snapshot(active(index)));
  const graph = vertices({...scope, index, sources, releases});
  const scores = new Map<string, Impact>();
  for (const vertex of graph.values()) {
    if (vertex.unknown || vertex.waiting.size > 0) continue;
    scores.set(vertex.id, trace(vertex, outlook));
  }
  const leaders = [...scores]
    .filter(([, impact]) => impact.score > 0)
    .toSorted(([a, x], [b, y]) => y.score - x.score || a.localeCompare(b))
    .slice(0, 5);
  return {scores, leaders, coverage: sources.size, repository: scope.repository, outlook};
}
