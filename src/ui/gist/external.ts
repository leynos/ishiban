/** @file Resolve project-qualified selectors against one immutable upstream snapshot. */
import type {Task} from './format';

export type Requirement = NonNullable<Task['external_requires']>[number];
/** A task, or a numbered detail that names the task which owns it. */
export type Item = Pick<Task, 'number' | 'title' | 'state'> & {readonly owner?: Task};
export interface Fact {
  label: string;
  open: readonly Item[];
  state: 'unverified' | 'blocked' | 'met';
}
/** The fields that place and judge one member of a snapshot. */
interface Member {
  readonly number: string;
  readonly state: string;
  readonly owner?: object;
}
export interface Snapshot<T extends Member = Item> {
  /** Tasks and, where the source has them, numbered details in source order. */
  items: readonly T[];
  groups: ReadonlyMap<string, readonly T[]>;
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
  const open = openRange(source, start, end ?? start);
  if (!open) return unknown;
  return {label, open, state: open.length > 0 ? 'blocked' : 'met'};
}
/** Place a task or section by its boundary task, and otherwise a numbered detail by itself. */
function position<T extends Member>({items, groups}: Snapshot<T>, anchor: string, edge: 0 | -1) {
  const task = groups.get(anchor)?.at(edge);
  return task ? items.indexOf(task) : items.findIndex((item) => item.owner !== undefined && item.number === anchor);
}
/** List the open items of an inclusive source-order range.
 * @param source Ordered roadmap or portfolio evidence.
 * @param start First anchor, for example 6.9.
 * @param end Last inclusive anchor.
 * @returns Open members, or undefined when the range cannot be verified.
 */
export function openRange<T extends Member>(source: Snapshot<T>, start: string, end: string) {
  const left = position(source, start, 0);
  const right = position(source, end, -1);
  if (left === -1 || right < left) return;
  const span = source.items.slice(left, right + 1);
  const covered = new Set<object | undefined>(span);
  // A detail counts only as an endpoint, or when the range does not include its task.
  const isEndpoint = (index: number) => index === 0 || index === span.length - 1;
  const isCovered = (item: T, index: number) => !isEndpoint(index) && covered.has(item.owner);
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
