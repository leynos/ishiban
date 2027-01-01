/** @file Resolve project-qualified selectors against one immutable upstream snapshot. */
import type {Task} from './model';

export type Requirement = NonNullable<Task['external_requires']>[number];
/** A task, or a numbered detail that names the task which owns it. */
export type Item = Pick<Task, 'number' | 'title' | 'state'> & {readonly owner?: Task};
export interface Fact {
  label: string;
  open: readonly Item[];
  state: 'unverified' | 'blocked' | 'met';
}
export interface Snapshot {
  /** Tasks and numbered details in source order. */
  items: readonly Item[];
  groups: ReadonlyMap<string, readonly Task[]>;
}

/** Use source order for inclusive ranges such as 6.9–6.11. Never guess a missing endpoint.
 * @param requirement Project and source endpoints.
 * @param source Selected project snapshot.
 * @returns Completion and open tasks or details, or unverified evidence.
 */
export function resolve(requirement: Requirement, source?: Snapshot): Fact {
  const {project, start, end} = requirement;
  const label = `${project} ${start}${end ? `–${end}` : ''}`;
  const unknown: Fact = {label, state: 'unverified', open: []};
  if (!source) return unknown;
  const open = blockers(source, start, end ?? start);
  if (!open) return unknown;
  return {label, open, state: open.length > 0 ? 'blocked' : 'met'};
}
/** Place a task or section by its boundary task, and otherwise a numbered detail by itself. */
function position({items, groups}: Snapshot, anchor: string, edge: 0 | -1) {
  const task = groups.get(anchor)?.at(edge);
  return task ? items.indexOf(task) : items.findIndex((item) => item.owner !== undefined && item.number === anchor);
}
/** List the open items of an inclusive source-order range, or nothing for a bad range. */
function blockers(source: Snapshot, start: string, end: string) {
  const left = position(source, start, 0);
  const right = position(source, end, -1);
  if (left === -1 || right < left) return;
  const span = source.items.slice(left, right + 1);
  const covered = new Set<Item | undefined>(span);
  // A detail counts only as an endpoint, or when the range does not include its task.
  const isEndpoint = (index: number) => index === 0 || index === span.length - 1;
  const isCovered = (item: Item, index: number) => !isEndpoint(index) && covered.has(item.owner);
  const judged = span.flatMap((item, index) => (isCovered(item, index) ? [] : [item]));
  return judged.filter((item) => item.state === 'open');
}

/** Include every open anchor in accessible graph names and the inspector.
 * @param fact One resolved selector.
 * @returns Project and blocker titles.
 */
export function describeFact(fact: Fact) {
  return `${fact.label} · ${fact.open.length > 0 ? fact.open.map((t) => `${t.number} ${t.title}`).join(', ') : fact.state}`;
}
