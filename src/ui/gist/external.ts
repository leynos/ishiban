/** @file Resolve project-qualified selectors against one immutable upstream snapshot. */
import type {Task} from './model';

export type Requirement = NonNullable<Task['external_requires']>[number];
export interface Fact {
  label: string;
  open: readonly Task[];
  state: 'unverified' | 'blocked' | 'met';
}
export interface Snapshot<T = Task> {
  tasks: readonly T[];
  groups: ReadonlyMap<string, readonly T[]>;
}

/** Use source order for inclusive ranges such as 6.9–6.11. Never guess a missing endpoint.
 * @param requirement Project and source endpoints.
 * @param source Selected project snapshot.
 * @returns Completion and open tasks, or unverified evidence.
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
/** Expand each endpoint to its boundary task before slicing the upstream order.
 * @param source Ordered task or portfolio evidence.
 * @param start First anchor, for example 6.9.
 * @param end Last inclusive anchor.
 * @returns Open members or undefined when the range cannot be verified.
 */
export function openRange<T extends {state: string}>(source: Snapshot<T>, start: string, end: string) {
  const first = source.groups.get(start)?.at(0);
  const last = source.groups.get(end)?.at(-1);
  const {tasks} = source;
  if (!first || !last) return;
  const left = tasks.indexOf(first);
  const right = tasks.indexOf(last);
  if (left === -1 || right < left) return;
  return tasks.slice(left, right + 1).filter((task) => task.state === 'open');
}

/** Include every open anchor in accessible graph names and the inspector.
 * @param fact One resolved selector.
 * @returns Project and blocker titles.
 */
export function describeFact(fact: Fact) {
  return `${fact.label} · ${fact.open.length > 0 ? fact.open.map((t) => `${t.number} ${t.title}`).join(', ') : fact.state}`;
}

/** Ignore case and common repository name separators. */
const normalize = (name: string) => name.toLowerCase().replaceAll(/[-_.]/g, '');
/** Accept OrthoConfig for ortho-config only when the linked name is unique.
 * @param project Name in the roadmap.
 * @param scope Linked repositories for this workspace.
 * @returns Unique repository or an empty string.
 */
export function binding(project: string, scope?: {options: readonly string[]; repository: string; isDemo: boolean}) {
  if (!scope || scope.isDemo) return '';
  const matches = scope.options.filter(
    (name) => name !== scope.repository && normalize(name.split('/')[1] ?? '') === normalize(project)
  );
  return matches.length === 1 ? (matches[0] ?? '') : '';
}
