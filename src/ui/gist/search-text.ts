/** @file List the roadmap text that a search can match, without the export's key names. */
import type {Detail, Entry, Phase, Step} from './model';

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
