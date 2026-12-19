/** @file Pure task-annotation selectors, status options, and merge policy. */
import type {TaskAnnotation, TaskStatus} from '../contracts';
import type {SessionFamily} from '../session-families';

export const MAX_TASK_NOTE_CHARS = 4096;

/** One partial annotation edit, with omitted fields left unchanged. */
export interface AnnotationFieldEdit {
  readonly status?: TaskStatus | null | undefined;
  readonly note?: string | undefined;
  readonly field?: 'status' | 'note' | undefined;
}

/** One full annotation write sent by a view. */
export interface TaskAnnotationWrite {
  readonly taskId: string;
  readonly status: TaskStatus | null;
  readonly note: string;
  readonly field?: 'status' | 'note' | undefined;
}

/** Effective status and note after applying one partial edit. */
export interface AnnotationFields {
  readonly status: TaskStatus | null;
  readonly note: string;
}

/** Keep the saved note while applying a status-only edit. */
function statusAnnotationEdit(
  status: TaskStatus | null | undefined,
  previous: TaskAnnotation | undefined
): AnnotationFields {
  return {status: status ?? null, note: previous?.note ?? ''};
}

/** Keep the saved status while applying a note-only edit. */
function noteAnnotationEdit(note: string | undefined, previous: TaskAnnotation | undefined): AnnotationFields {
  return {status: previous?.status ?? null, note: note ?? ''};
}

/** Resolve an explicit field-specific edit, or undefined for a full write. */
function fieldSpecificAnnotationEdit(
  edit: AnnotationFieldEdit,
  previous: TaskAnnotation | undefined
): AnnotationFields | undefined {
  switch (edit.field) {
    case 'status': {
      return statusAnnotationEdit(edit.status, previous);
    }
    case 'note': {
      return noteAnnotationEdit(edit.note, previous);
    }
    default: {
      return undefined;
    }
  }
}

/**
 * Merge one partial edit with its sibling field according to the API contract.
 * @param edit Status and/or note fields supplied by the caller.
 * @param previous Previously saved record, when present.
 * @returns Effective status and untrimmed note before clear calculation.
 * @example
 * mergeAnnotationEdit({status: 'blocked'}, {status: null, note: 'Keep me', updatedAt: '2026-12-09T20:00:00Z'});
 */
export function mergeAnnotationEdit(edit: AnnotationFieldEdit, previous: TaskAnnotation | undefined): AnnotationFields {
  const fieldEdit = fieldSpecificAnnotationEdit(edit, previous);
  if (fieldEdit) return fieldEdit;
  return {
    status: edit.status === undefined ? (previous?.status ?? null) : edit.status,
    note: edit.note === undefined ? (previous?.note ?? '') : edit.note
  };
}

/**
 * Normalize one edit into the fields stored by demo and live annotations.
 * @param edit Status and/or note fields supplied by the caller.
 * @param previous Previously saved record, when present.
 * @returns Trimmed fields, or null when both fields clear the record.
 * @example
 * normalizeAnnotationEdit({status: null, note: '   '}, saved); // null
 */
export function normalizeAnnotationEdit(edit: AnnotationFieldEdit, previous?: TaskAnnotation): AnnotationFields | null {
  const {status, note} = mergeAnnotationEdit(edit, previous);
  const trimmed = note.trim();
  if (status === null && trimmed.length === 0) return null;
  return {status, note: trimmed};
}

/**
 * Read a persisted annotation only when the record owns that task key.
 * @param annotations Persisted annotation records keyed by task ID.
 * @param taskId Original task identity to look up.
 * @returns The own annotation record, or undefined for missing or inherited keys.
 */
export function annotationForTask(
  annotations: Readonly<Record<string, TaskAnnotation>>,
  taskId: string
): TaskAnnotation | undefined {
  return Object.hasOwn(annotations, taskId) ? annotations[taskId] : undefined;
}

/**
 * Prefer a new root's own annotation, then the first annotated former root.
 * @param family Current task family including its former member IDs.
 * @param annotations Persisted annotation records keyed by task ID.
 * @returns The selected edit target and its annotation, when present.
 */
export function annotationForFamily(family: SessionFamily, annotations: Readonly<Record<string, TaskAnnotation>>) {
  const rootAnnotation = annotationForTask(annotations, family.rootId);
  if (rootAnnotation !== undefined) return {taskId: family.rootId, annotation: rootAnnotation};
  const former = family.members.find((member) => annotationForTask(annotations, member.sessionId) !== undefined);
  const taskId = former?.sessionId ?? family.rootId;
  return {taskId, annotation: annotationForTask(annotations, taskId)};
}

/** One family member kept independently editable after its saved row is cleared. */
export interface FamilyAnnotationTarget {
  readonly taskId: string;
  readonly title: string;
  readonly annotation: TaskAnnotation | undefined;
}

/**
 * Return annotated or retained members other than the inspector's primary target.
 * @param family Current task family with its original member identities.
 * @param annotations Persisted annotation records keyed by original task ID.
 * @param primaryTaskId Identity already shown in the primary inspector editor.
 * @param retainedIds IDs whose editors have been shown during this inspection.
 * @returns Relevant members in deterministic family order, even after a clear.
 */
export function additionalAnnotationsForFamily(
  family: SessionFamily,
  annotations: Readonly<Record<string, TaskAnnotation>>,
  primaryTaskId: string,
  retainedIds: ReadonlySet<string> = new Set()
): readonly FamilyAnnotationTarget[] {
  const targets: FamilyAnnotationTarget[] = [];
  for (const member of family.members) {
    if (member.sessionId === primaryTaskId) continue;
    const annotation = annotationForTask(annotations, member.sessionId);
    if (annotation !== undefined || retainedIds.has(member.sessionId)) {
      targets.push({taskId: member.sessionId, title: member.title, annotation});
    }
  }
  return targets;
}

/** One user-selectable task status entry in the extensible status enumeration. */
export interface TaskStatusOption {
  readonly value: TaskStatus;
  readonly label: string;
}

/** Supported user-applied task statuses shown in the context menu and inspector. */
export const TASK_STATUS_OPTIONS: readonly TaskStatusOption[] = [
  {value: 'blocked', label: 'Blocked'},
  {value: 'prioritized', label: 'Prioritized'}
];

const TASK_STATUS_LABELS: Record<TaskStatus, string> = {
  blocked: 'Blocked',
  prioritized: 'Prioritized'
};

/**
 * Read the public human-readable label for a task status value.
 * @param status Task status enumeration value, null, or undefined.
 * @returns The display label for the status, or 'None' when unset.
 */
export function taskStatusLabel(status: TaskStatus | null | undefined): string {
  return status ? TASK_STATUS_LABELS[status] : 'None';
}

/**
 * Parse a menu or select value into a validated task status or null.
 * @param value Raw menu or select option string.
 * @returns The matching TaskStatus literal, or null when unset or unknown.
 */
export function parseTaskStatusValue(value: string): TaskStatus | null {
  const match = TASK_STATUS_OPTIONS.find((option) => option.value === value);
  return match ? match.value : null;
}

/** Callback persisting one task's status enumeration and note text. */
export type SaveTaskAnnotation = (
  taskId: string,
  status: TaskStatus | null,
  note: string,
  field?: 'status' | 'note'
) => Promise<TaskAnnotation | null>;
