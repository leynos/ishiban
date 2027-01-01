/** @file Score the work that one completion releases, using dependency facts alone. */

/** One open task, with the open tasks that it waits for. */
export interface OpenTask {
  id: string;
  waiting: ReadonlySet<string>;
  /** Set when any requirement lacks usable evidence. */
  isUnverified: boolean;
}
interface Vertex {
  id: string;
  waiting: ReadonlySet<string>;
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

/** Follow each prerequisite back to the tasks that wait for it. */
function connect(tasks: readonly OpenTask[]) {
  const graph = new Map(tasks.map(({id, waiting}): [string, Vertex] => [id, {id, waiting, children: []}]));
  for (const vertex of graph.values()) {
    for (const id of vertex.waiting) graph.get(id)?.children.push(vertex);
  }
  return graph;
}

/** Name the tasks whose whole prerequisite chain is known and free of cycles. */
function resolvable(tasks: readonly OpenTask[]) {
  const graph = connect(tasks);
  // An unverified task never opens, so its count can never reach zero. Nor can
  // the count of a task in a cycle, or of one that waits for an unlisted task.
  const pending = new Map(tasks.map((t) => [t.id, t.isUnverified ? Number.POSITIVE_INFINITY : t.waiting.size]));
  const names = new Set(tasks.flatMap((t) => (pending.get(t.id) === 0 ? [t.id] : [])));
  for (const name of names) {
    for (const {id} of graph.get(name)?.children ?? []) {
      const remaining = (pending.get(id) ?? 0) - 1;
      pending.set(id, remaining);
      if (remaining === 0) names.add(id);
    }
  }
  return names;
}

/** Collect every task that a completion could reach. */
function descendants(root: Vertex) {
  const reachable = new Map([[root.id, root]]);
  for (const parent of reachable.values()) {
    for (const child of parent.children) {
      reachable.set(child.id, child);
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

/** Count each descendant once, however many paths lead to it. */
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

/** Match Python string ordering across locales, including characters beyond U+FFFF. */
function compareIdentity(left: string, right: string): number {
  let offset = 0;
  for (const character of left) {
    const difference = (character.codePointAt(0) ?? 0) - (right.codePointAt(offset) ?? -1);
    if (difference !== 0) return difference;
    // Equal code points occupy the same number of UTF-16 units on both sides.
    offset += character.length;
  }
  return left.length - right.length;
}

/** List the best candidates first, breaking ties by name. */
function shortlist(scores: ReadonlyMap<string, Impact>) {
  return [...scores]
    .filter(([, impact]) => impact.score > 0)
    .toSorted(([a, x], [b, y]) => y.score - x.score || compareIdentity(a, b))
    .slice(0, 5);
}

/** Score every task that can start now. Work behind a missing or circular requirement earns nothing.
 * @param tasks Open tasks across the portfolio, with their open prerequisites.
 * @param outlook Ranking rule.
 * @returns An impact for each candidate, and the five highest positive scores.
 * @example
 * rankUnlocks([{id: 'a', waiting: new Set(), isUnverified: false}], 'Immediate').scores.get('a')?.score; // 0
 */
export function rankUnlocks(tasks: readonly OpenTask[], outlook: Outlook) {
  const names = resolvable(tasks);
  const graph = connect(tasks.filter((task) => names.has(task.id)));
  const scores = new Map<string, Impact>();
  for (const vertex of graph.values()) {
    if (vertex.waiting.size === 0) scores.set(vertex.id, trace(vertex, outlook));
  }
  return {scores, leaders: shortlist(scores)};
}
