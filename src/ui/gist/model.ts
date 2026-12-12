/** @file Decode Mapsplice v2 and derive progress without changing canonical tasks. */
import {Schema as S} from 'effect';
import type {Session} from '../../contracts';
import examples from './examples.json';

interface Entry {
  readonly key: string | null;
  readonly value: string;
  readonly entries: readonly Entry[];
}
const EntrySchema: S.Codec<Entry, Entry> = S.Struct({
  key: S.NullOr(S.String),
  value: S.String,
  entries: S.Array(S.suspend(() => EntrySchema))
});
const anchor = S.String.check(S.isPattern(/^\d+(?:\.\d+)*$/));
const fields = {title: S.String, requires: S.Array(anchor), entries: S.Array(EntrySchema)};
const state = S.Literals(['open', 'done']);
interface Detail {
  readonly number: string | null;
  readonly title: string;
  readonly state: 'open' | 'done';
  readonly requires: readonly string[];
  readonly entries: readonly Entry[];
  readonly details: readonly Detail[];
}
const DetailSchema: S.Codec<Detail, Detail> = S.Struct({
  ...fields,
  number: S.NullOr(S.String),
  state,
  details: S.Array(S.suspend(() => DetailSchema))
});
const TaskSchema = S.Struct({...fields, number: anchor, state, details: S.Array(DetailSchema)});
const StepSchema = S.Struct({
  ...fields,
  number: anchor,
  question: S.NullOr(S.String),
  tasks: S.Array(TaskSchema),
  trailing: S.Array(EntrySchema)
});
const PhaseSchema = S.Struct({...fields, number: anchor, steps: S.Array(StepSchema), trailing: S.Array(EntrySchema)});
export const ExportSchema = S.Struct({format_version: S.Literal(2), phases: S.Array(PhaseSchema)});
export type Data = typeof ExportSchema.Type;
export type Task = typeof TaskSchema.Type;
export type Phase = typeof PhaseSchema.Type;
export type Step = typeof StepSchema.Type;
export type Anchor = Task | Phase | Step;
export type Status = 'done' | 'ready' | 'blocked' | 'in flight';
export interface Link {
  title: string;
  stage: string;
  id: string;
  pr: string;
  coderabbit: boolean;
}
export const samples = new Map(Object.entries(examples));
export const filters = ['all', 'ready', 'blocked', 'in flight', 'done'] as const;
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
/** Match exact dotted tokens and one current generated branch prefix. */
function sessionAnchors(session: Session, taskNumbers: ReadonlySet<string>) {
  const sources = [session.branchName, session.title, ...session.pullRequests.map((pr) => pr.title)];
  const dotted = sources.join(' ').match(/(?<![\d.])\d+(?:\.\d+){2,}(?!\.\d|\d)/g) ?? [];
  const branch = branchAnchor(session.branchName, taskNumbers);
  return branch === null ? dotted : [...dotted, branch];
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
  const taskNumbers = new Set(
    data.phases.flatMap((phase) => phase.steps.flatMap((step) => step.tasks.map((task) => task.number)))
  );
  const result = new Map<string, Link>();
  for (const session of sessions.toSorted((a, b) => a.lastEventId - b.lastEventId)) {
    const pr = session.pullRequests[0]?.url.split('/').at(-1);
    const link = {
      title: session.title,
      stage: session.stage,
      id: session.sessionId,
      pr: pr ? `#${pr}` : 'Lody',
      coderabbit: !!session.hasCodeRabbitReview
    };
    for (const anchor of sessionAnchors(session, taskNumbers)) result.set(anchor, link);
  }
  return result;
}
/** Classify a task from completion, dependency progress and live session links. */
function taskStatus(task: Task, complete: (number: string) => boolean, sessions: Map<string, Link>): Status {
  if (complete(task.number)) return 'done';
  if (task.requires.some((number) => !complete(number))) return 'blocked';
  return sessions.has(task.number) ? 'in flight' : 'ready';
}
/**
 * Index sections and direct dependency edges in source order.
 * @param data Immutable Mapsplice document.
 * @param sessions Matching Lody evidence.
 * @returns Selectable nodes, completion and dependency lookups.
 */
export function indexRoadmap(data: Data, sessions: Map<string, Link>) {
  const nodes = new Map<string, Anchor>();
  const groups = new Map<string, readonly Task[]>();
  const tasks: Task[] = [];
  const children = new Map<string, Anchor[]>();
  function register(node: Anchor, items: readonly Task[]) {
    nodes.set(node.number, node);
    groups.set(node.number, items);
    for (const parent of node.requires) {
      const dependents = children.get(parent) ?? [];
      dependents.push(node);
      children.set(parent, dependents);
    }
  }
  for (const phase of data.phases) {
    register(
      phase,
      phase.steps.flatMap((step) => step.tasks)
    );
    for (const step of phase.steps) {
      register(step, step.tasks);
      for (const task of step.tasks) {
        tasks.push(task);
        register(task, [task]);
      }
    }
  }
  const counts = (number: string) => progress(groups.get(number) ?? []);
  const complete = (number: string) => {
    const {done, total} = counts(number);
    return total > 0 && done === total;
  };
  const status = (task: Task) => taskStatus(task, complete, sessions);
  return {nodes, counts, children, tasks, sessions, complete, status, overall: progress(tasks)};
}
export type Index = ReturnType<typeof indexRoadmap>;
