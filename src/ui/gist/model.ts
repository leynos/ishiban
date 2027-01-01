/** @file Derive links and progress from validated roadmaps without changing canonical tasks. */
import type {Session} from '../../contracts';
import {resolve, type Item, type Snapshot} from './external';
import type {Anchor, Data, Detail, NumberedDetail, Step, Task} from './format';

export type Status = 'unverified' | 'done' | 'ready' | 'blocked' | 'in flight';
export interface Link {
  title: string;
  stage: string;
  id: string;
  pr: string;
  coderabbit: boolean;
}
export const filters = ['all', 'unverified', 'ready', 'blocked', 'in flight', 'done'] as const;
export type Filter = (typeof filters)[number];
const MAX_GENERATED_BRANCH_LENGTH = 120;

/**
 * Count completed numbered tasks. Details never inflate the denominator.
 * @param tasks Tasks in a phase, step or entire document.
 * @returns Totals and a rounded percentage for display.
 */
export function progress(tasks: readonly Task[]) {
  const total = tasks.length;
  const done = tasks.filter((t) => t.state === 'done').length;
  return {total, done, percent: total ? Math.round((done / total) * 100) : 0};
}
/** Find the longest current task anchor at the start of a generated branch. */
function branchAnchor(branch: string | null, taskNumbers: ReadonlySet<string>): string | null {
  if (branch === null || branch.length > MAX_GENERATED_BRANCH_LENGTH) return null;
  const prefix = branch.match(/^\d+(?:-\d+){2,}(?=-|$)/u)?.[0];
  if (prefix === undefined) return null;
  const components = prefix.split('-');
  for (let count = components.length; count >= 3; count -= 1) {
    const candidate = components.slice(0, count).join('.');
    if (taskNumbers.has(candidate)) return candidate;
  }
  return null;
}
/** Match exact dotted tokens and one current generated branch prefix.
 * @param session Repository-scoped observation.
 * @param taskNumbers Recognized task identifiers.
 * @returns Matching source anchors.
 */
export function sessionAnchors(session: Session, taskNumbers: ReadonlySet<string>) {
  const sources = [session.branchName, session.title, ...session.pullRequests.map((pr) => pr.title)];
  const dotted = sources.join(' ').match(/(?<![\d.])\d+(?:\.\d+){2,}(?!\.\d|\d)/g) ?? [];
  const branch = branchAnchor(session.branchName, taskNumbers);
  return branch === null ? dotted : [...dotted, branch];
}
/** Collect the numbers that a generated branch may name. */
function numberedTasks(data: Data): ReadonlySet<string> {
  return new Set(data.phases.flatMap((phase) => phase.steps.flatMap((step) => step.tasks.map((task) => task.number))));
}
/** Describe a session for its task row, with the number of its first pull request. */
function sessionLink(session: Session): Link {
  const pr = session.pullRequests[0]?.url.split('/').at(-1);
  return {
    title: session.title,
    stage: session.stage,
    id: session.sessionId,
    pr: pr ? `#${pr}` : 'Lody',
    coderabbit: !!session.hasCodeRabbitReview
  };
}
/**
 * Match only sessions already scoped to the selected repository.
 * @param sessions Unarchived snapshot members.
 * @param data Current verified roadmap. Only its task anchors may match branches.
 * @returns Latest observed session per anchor.
 */
export function links(sessions: readonly Session[], data: Data) {
  const taskNumbers = numberedTasks(data);
  const result = new Map<string, Link>();
  for (const session of sessions.toSorted((a, b) => a.lastEventId - b.lastEventId)) {
    const link = sessionLink(session);
    for (const anchor of sessionAnchors(session, taskNumbers)) result.set(anchor, link);
  }
  return result;
}
/** Match only explicit foreign selectors, even when a local task shares the number. */
function dependencies(node: Anchor, external: ReadonlyMap<string, Snapshot>) {
  if (!('external_requires' in node)) return [];
  return (node.external_requires ?? []).map((r) => resolve(r, external.get(r.project)));
}
/** Classify an anchor without turning structural details into task totals. */
function anchorStatus(
  node: Anchor,
  complete: (number: string) => boolean,
  sessions: Map<string, Link>,
  external: ReadonlyMap<string, Snapshot>
): Status {
  if (complete(node.number)) return 'done';
  if (node.requires.some((number) => !complete(number))) return 'blocked';
  const facts = dependencies(node, external);
  if (facts.some((f) => f.state === 'blocked')) return 'blocked';
  if (facts.some((f) => f.state === 'unverified')) return 'unverified';
  return sessions.has(node.number) ? 'in flight' : 'ready';
}
/** Register only numbered nested details as selectable dependency anchors. */
function registerDetails(details: readonly Detail[], register: (node: NumberedDetail) => void): void {
  for (const detail of details) {
    if (detail.number !== null) register({...detail, number: detail.number});
    registerDetails(detail.details, register);
  }
}
/** Visit every task and numbered detail while keeping section task groups intact. */
function visitRoadmap(data: Data, register: (node: Anchor, items: readonly Task[]) => void) {
  const tasks: Task[] = [];
  const items: Item[] = [];
  for (const phase of data.phases) {
    register(
      phase,
      phase.steps.flatMap((step) => step.tasks)
    );
    for (const step of phase.steps) {
      register(step, step.tasks);
      for (const task of step.tasks) {
        tasks.push(task);
        items.push(task);
        register(task, [task]);
        registerDetails(task.details, (detail) => {
          items.push({number: detail.number, title: detail.title, state: detail.state, owner: task});
          register(detail, []);
        });
      }
    }
  }
  return {tasks, items};
}
/**
 * Index sections and direct dependency edges in source order.
 * @param data Immutable Mapsplice document.
 * @param sessions Matching Lody evidence.
 * @param external Selected upstream roadmaps keyed by project.
 * @returns Selectable nodes, completion and dependency lookups.
 */
export function indexRoadmap(
  data: Data,
  sessions: Map<string, Link>,
  external: ReadonlyMap<string, Snapshot> = new Map()
) {
  const nodes = new Map<string, Anchor>();
  const groups = new Map<string, readonly Task[]>();
  const children = new Map<string, Anchor[]>();
  function register(node: Anchor, items: readonly Task[]) {
    // Keep the first entry when a duplicate-numbered detail collides with a task
    // so overall open/complete counts stay consistent with the task row.
    if (!nodes.has(node.number)) {
      nodes.set(node.number, node);
      groups.set(node.number, items);
    }
    for (const parent of node.requires) {
      const dependents = children.get(parent) ?? [];
      dependents.push(node);
      children.set(parent, dependents);
    }
  }
  const {tasks, items} = visitRoadmap(data, register);
  const counts = (number: string) => progress(groups.get(number) ?? []);
  const complete = (number: string) => {
    const node = nodes.get(number);
    if (node && 'state' in node) return node.state === 'done';
    const {done, total} = counts(number);
    return total > 0 && done === total;
  };
  const status = (node: Anchor) => anchorStatus(node, complete, sessions, external);
  return {
    groups,
    facts: (node: Anchor) => dependencies(node, external),
    nodes,
    counts,
    children,
    tasks,
    items,
    sessions,
    complete,
    status,
    overall: progress(tasks)
  };
}
export type Index = ReturnType<typeof indexRoadmap>;

/** Resolve a numbered detail through the existing source-order owner index.
 * @param index Indexed roadmap.
 * @param anchor Task or nested detail number.
 * @returns The task whose row contains the anchor, when present.
 * @example taskForAnchor(indexRoadmap(roadmap, new Map()), '2.1.1')
 */
export function taskForAnchor(index: Index, anchor: string): Task | undefined {
  const item = index.items.find((candidate) => candidate.number === anchor);
  return item?.owner ?? index.tasks.find((task) => task.number === anchor);
}

/** Locate the source step for a task, detail or step anchor.
 * @param data Verified roadmap document.
 * @param index Indexed task and detail ownership.
 * @param anchor Source number to locate.
 * @returns The containing step, or undefined for another kind of anchor.
 * @example stepForAnchor(roadmap, index, '2.1.1')
 */
export function stepForAnchor(data: Data, index: Index, anchor: string): Step | undefined {
  const steps = data.phases.flatMap((phase) => phase.steps);
  const direct = steps.find((step) => step.number === anchor);
  if (direct) return direct;
  const task = taskForAnchor(index, anchor);
  return task ? steps.find((step) => step.tasks.includes(task)) : undefined;
}
