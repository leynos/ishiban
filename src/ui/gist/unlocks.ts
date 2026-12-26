/** @file Translate roadmap evidence into the open tasks that the unlock policy scores.
 * The viewed project uses its displayed export. Other projects use cached default branches.
 */
import type {RoadmapGraph} from '../../studio-contracts';
import {openRange, type Snapshot} from './external';
import {binding} from './revision-rules';
import type {Index} from './model';
import {type OpenTask, type Outlook, rankUnlocks} from '../../unlock-policy';

type Graph = typeof RoadmapGraph.Type;
type Task = Graph['tasks'][number];
export type Portfolio = ReadonlyMap<string, Graph>;
type Sources = Map<string, Snapshot<Task>>;
/** Collects gates while one task's requirements are read. */
interface Draft extends OpenTask {
  waiting: Set<string>;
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
function collect(draft: Draft, repository: string, tasks: readonly Task[] | undefined) {
  if (!tasks) {
    draft.isUnverified = true;
    return;
  }
  for (const task of tasks) {
    if (task.state === 'open') draft.waiting.add(`${repository}/${task.number}`);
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
  const draft: Draft = {id: `${repository}/${task.number}`, waiting: new Set(), isUnverified: false};
  for (const required of task.requires) {
    const group = source.groups.get(required);
    collect(draft, repository, group?.length ? group : undefined);
  }
  if (repository === context.repository) selectedRequirements(context, task, draft);
  else cachedRequirements(context, repository, task, draft);
  return draft;
}

/** A release tag is immutable. Completing an open task on HEAD cannot change that tag. */
function selectedRequirements(context: Context, task: Task, draft: Draft) {
  const {index, options, releases, repository} = context;
  const node = index.nodes.get(task.number);
  if (!node) return;
  const facts = index.facts(node);
  for (const [i, r] of task.external_requires.entries()) {
    const upstream = binding(r.project, {options, repository, isDemo: false});
    const fact = facts[i];
    if (fact?.state === 'met') continue;
    if (fact?.state !== 'blocked' || releases.includes(upstream)) {
      draft.isUnverified = true;
      continue;
    }
    fact.open.forEach((open) => draft.waiting.add(`${upstream}/${open.number}`));
  }
}

/** Other consumers use linked projects' cached default branches. */
function cachedRequirements(context: Context, repository: string, task: Task, draft: Draft) {
  for (const r of task.external_requires) {
    const upstream = binding(r.project, {repository, options: context.options, isDemo: false});
    const other = context.sources.get(upstream);
    collect(draft, upstream, other && openRange(other, r.start, r.end ?? r.start));
  }
}

/** Only open tasks can contribute to future dependency chains. */
function openTasks(context: Context) {
  return [...context.sources].flatMap(([repository, source]) =>
    source.items.filter((task) => task.state !== 'done').map((task) => dependencies(context, repository, source, task))
  );
}

/** Rank the portfolio without following URLs or changing the source evidence.
 * @param scope Selected repository and accessible project names.
 * @param index Current local document, including upstream selections.
 * @param outlook Ranking rule, defaulting to the final outstanding prerequisite.
 * @param releases Upstreams pinned to an immutable release in this view.
 * @returns Immediate unlocks and conditional later work per open task, with the number of roadmaps read.
 */
export function unlocks(
  scope: {repository: string; options: readonly string[]; portfolio?: Portfolio},
  index: Index,
  outlook: Outlook = 'Immediate',
  releases: readonly string[] = []
) {
  const {repository, options, portfolio} = scope;
  // The displayed export comes last, so it replaces the cached copy.
  const graphs = [...(portfolio ?? []), [repository, active(index)] as const];
  const sources: Sources = new Map(graphs.map(([name, graph]) => [name, snapshot(graph)]));
  const ranking = rankUnlocks(openTasks({repository, options, index, sources, releases}), outlook);
  return {...ranking, coverage: sources.size, repository, outlook};
}
