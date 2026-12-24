/** @file List the roadmap text that a search can match, without the export's key names. */
import type {Detail, Entry} from './model';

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
