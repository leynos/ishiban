/** @file Decode Mapsplice v2–v4 and derive progress without changing canonical tasks. */
import {Schema as S} from 'effect';
import type {Session} from '../../contracts';
import {resolve, type Item, type Snapshot} from './external';
import examples from './examples.json';

/** A GFM table from phase or step content, normalized by Mapsplice to the header width. */
export interface EntryTable {
  readonly header: readonly string[];
  readonly rows: readonly (readonly string[])[];
}
// Mapsplice pads or trims every row to the header width. A row of another width
// would shift the cells after it in the ledger grid, so refuse the export.
const TableSchema = S.Struct({header: S.Array(S.String), rows: S.Array(S.Array(S.String))}).check(
  S.makeFilter(({header, rows}) => rows.every((row) => row.length === header.length))
);
export interface Entry {
  readonly key: string | null;
  readonly value: string;
  readonly entries: readonly Entry[];
  // Version 3 declares `table` on every entry; version 2 predates it, so an
  // older installed exporter still decodes and simply has no tables.
  readonly table?: EntryTable | null;
}
const EntrySchema: S.Codec<Entry, Entry> = S.Struct({
  key: S.NullOr(S.String),
  value: S.String,
  entries: S.Array(S.suspend(() => EntrySchema)),
  table: S.optionalKey(S.NullOr(TableSchema))
});
const anchor = S.String.check(S.isPattern(/^\d+(?:\.\d+)*$/));
const fields = {title: S.String, requires: S.Array(anchor), entries: S.Array(EntrySchema)};
const state = S.Literals(['open', 'done']);
export interface Detail {
  readonly number: string | null;
  readonly title: string;
  readonly state: 'open' | 'done';
  readonly requires: readonly string[];
  readonly entries: readonly Entry[];
  readonly details: readonly Detail[];
}
const DetailSchema: S.Codec<Detail, Detail> = S.Struct({
  ...fields,
  number: S.NullOr(anchor),
  state,
  details: S.Array(S.suspend(() => DetailSchema))
});
const selector = S.Struct({
  project: S.String.check(S.isPattern(/^[a-zA-Z][a-zA-Z0-9_-]*$/)),
  start: anchor,
  end: S.NullOr(anchor)
});
const TaskSchema = S.Struct({
  ...fields,
  external_requires: S.optionalKey(S.Array(selector)),
  number: anchor,
  state,
  details: S.Array(DetailSchema)
});
const StepSchema = S.Struct({
  ...fields,
  number: anchor,
  question: S.NullOr(S.String),
  tasks: S.Array(TaskSchema),
  trailing: S.Array(EntrySchema)
});
const PhaseSchema = S.Struct({...fields, number: anchor, steps: S.Array(StepSchema), trailing: S.Array(EntrySchema)});
/** Mapsplice export versions this viewer reads; v4 adds project-qualified selectors. */
export const FORMAT_VERSIONS = [2, 3, 4] as const;
export const ExportSchema = S.Struct({format_version: S.Literals(FORMAT_VERSIONS), phases: S.Array(PhaseSchema)}).check(
  S.makeFilter((doc) =>
    doc.phases.every((p) =>
      p.steps.every((s) => s.tasks.every((t) => (doc.format_version === 4) === (t.external_requires !== undefined)))
    )
  )
);
export type Data = typeof ExportSchema.Type;
export type Task = typeof TaskSchema.Type;
export type Phase = typeof PhaseSchema.Type;
export type Step = typeof StepSchema.Type;
export type NumberedDetail = Detail & {readonly number: string};
export type Anchor = Task | Phase | Step | NumberedDetail;
export type Status = 'unverified' | 'done' | 'ready' | 'blocked' | 'in flight';
export interface Link {
  title: string;
  stage: string;
  id: string;
  pr: string;
  coderabbit: boolean;
}
export const samples = new Map(Object.entries(examples));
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
/** Describe one session, preferring its first pull request to a Lody label. */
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
 * @param sessions Unarchived snapshot members or synthetic demo links.
 * @param sample Optional fixture key for Demo.
 * @param data Current verified roadmap. Only its task anchors may match branches.
 * @returns Latest observed session per anchor.
 */
export function links(sessions: readonly Session[], sample: string, data: Data) {
  const example = samples.get(sample);
  if (example) return new Map<string, Link>(Object.entries(example.sessionsByAnchor));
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
