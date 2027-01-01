/** @file List the roadmap text that a search can match, without the export's key names. */
import type {Data, Detail, Entry, Phase, Step, Task} from './format';
import {stepForAnchor, taskForAnchor, type Filter, type Index} from './model';

/**
 * Collect the words that a reader sees in some entries.
 * @param entries Notes from a phase, step, task or detail.
 * @returns Keys, values and table cells in source order, including nested notes.
 */
export function entryText(entries: readonly Entry[]): string[] {
  return entries.flatMap((entry) => [
    entry.key ?? '',
    entry.value,
    ...(entry.table ? [...entry.table.header, ...entry.table.rows.flat()] : []),
    ...entryText(entry.entries)
  ]);
}
/**
 * Collect the words of nested task details.
 * @param details Details at any depth below one task.
 * @returns Numbers, titles and entry text in source order.
 */
export function detailText(details: readonly Detail[]): string[] {
  return details.flatMap((detail) => [
    detail.number ?? '',
    detail.title,
    ...entryText(detail.entries),
    ...detailText(detail.details)
  ]);
}
/**
 * Collect the words that belong to a phase itself, without its steps.
 * @param phase Phase with notes before and after its steps.
 * @returns Number, title and note text.
 */
export function phaseText(phase: Phase): string[] {
  return [phase.number, phase.title, ...entryText([...phase.entries, ...phase.trailing])];
}
/**
 * Collect the words that belong to a step itself, without its tasks.
 * @param step Step with notes before and after its tasks.
 * @returns Number, title, question and note text.
 */
export function stepText(step: Step): string[] {
  return [step.number, step.title, step.question ?? '', ...entryText([...step.entries, ...step.trailing])];
}
/**
 * Test a search against some text, without regard to case.
 * @param texts Words that a reader sees.
 * @param query Operator's search. An empty one matches everything.
 * @returns For example, true for `Deferred scope` and the query `defer`.
 */
export function showsText(texts: readonly string[], query: string): boolean {
  const wanted = query.toLowerCase();
  return !wanted || texts.some((text) => text.toLowerCase().includes(wanted));
}

export interface Filters {
  query: string;
  filter: Filter;
}
interface VisibleStep {
  readonly step: Step;
  readonly tasks: readonly Task[];
}

/**
 * Keep a task when its status and either its text or an ancestor match.
 * @param task Candidate task.
 * @param step Its containing step.
 * @param phase Its containing phase.
 * @param index Readiness and session evidence.
 * @param filter Required task status, or all.
 * @param query Search text.
 * @returns Whether the task should appear.
 * @example A query for a phase title finds every task in it under the All filter.
 */
export function matches(task: Task, {step, phase}: {step: Step; phase: Phase}, index: Index, {filter, query}: Filters) {
  if (filter !== 'all' && filter !== index.status(task)) return false;
  const own = [task.number, task.title, ...entryText(task.entries), ...detailText(task.details)];
  return showsText([...phaseText(phase), ...stepText(step), ...own], query);
}
/**
 * Match the notes of a section without tasks, which has no status of its own.
 * @param section Taskless phase or step.
 * @param texts Searchable section and parent text.
 * @param filter Selected readiness filter.
 * @param query Search text.
 * @returns Whether the section has matching notes.
 * @example The Ready filter hides even an exact match for a trailing note.
 */
export function showsNotes(section: Step | Phase, texts: readonly string[], {filter, query}: Filters) {
  const hasNotes = section.entries.length + section.trailing.length > 0;
  return filter === 'all' && hasNotes && showsText(texts, query);
}
/**
 * Select the steps to show, each with its matching tasks in source order.
 * @param phase Phase to search.
 * @param index Readiness and session evidence.
 * @param filters Search text and readiness filter.
 * @returns Visible steps paired with their matching tasks.
 * @example A matching step with only notes contributes an empty task list.
 */
export function visibleSteps(phase: Phase, index: Index, filters: Filters): readonly VisibleStep[] {
  return phase.steps.flatMap((step) => {
    const tasks = step.tasks.filter((task) => matches(task, {step, phase}, index, filters));
    if (step.tasks.length > 0) return tasks.length > 0 ? [{step, tasks}] : [];
    const isShown = filters.filter === 'all' && showsText([...phaseText(phase), ...stepText(step)], filters.query);
    return isShown ? [{step, tasks}] : [];
  });
}
/**
 * Keep matching steps with their phase, including steps that contain only notes.
 * @param phase Phase to search.
 * @param steps Steps retained by visibleSteps.
 * @param filters Search text and readiness filter.
 * @returns Whether to render the phase heading and notes.
 * @example A phase without steps can still match a query for its own notes.
 */
export function isPhaseShown(phase: Phase, steps: readonly VisibleStep[], filters: Filters) {
  if (steps.length > 0) return true;
  return phase.steps.every((step) => step.tasks.length === 0) && showsNotes(phase, phaseText(phase), filters);
}

/** Check filtered task membership independently of a step's disclosure state.
 * @param data Full roadmap document.
 * @param index Indexed task ownership and status.
 * @param filters Current search and status choices.
 * @param anchor Step, task or detail number.
 * @returns Whether a visible step contains the requested anchor.
 * @example isAnchorShown(data, index, {query: '', filter: 'all'}, '2.1.1')
 */
export function isAnchorShown(data: Data, index: Index, filters: Filters, anchor: string): boolean {
  const step = stepForAnchor(data, index, anchor);
  if (!step) return false;
  const task = taskForAnchor(index, anchor);
  for (const phase of data.phases) {
    const visible = visibleSteps(phase, index, filters).find((candidate) => candidate.step.number === step.number);
    if (visible) return task ? visible.tasks.some((candidate) => candidate.number === task.number) : true;
  }
  return false;
}
