/** @file Merge partial annotation edits in the unit and Chromium fixtures. */
import type {TaskAnnotation, TaskStatus} from '../src/contracts';

interface AnnotationEdit {
  readonly status?: TaskStatus | null | undefined;
  readonly note?: string | undefined;
}

/**
 * Retain the untouched field when a fixture receives a partial save.
 * @param edit Decoded status or note update from the test request.
 * @param previous Previously saved fixture record, when present.
 * @returns Effective status and trimmed note for the next record.
 * @example
 * mergeAnnotationFields({status: 'blocked'}, undefined).cleanNote; // ''
 */
export function mergeAnnotationFields(edit: AnnotationEdit, previous: TaskAnnotation | undefined) {
  const status = edit.status === undefined ? (previous?.status ?? null) : edit.status;
  const cleanNote = (edit.note ?? previous?.note ?? '').trim();
  return {status, cleanNote};
}
