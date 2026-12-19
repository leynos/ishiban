/** @file Own persistent task status options, API calls, and local board annotations. */
import {Effect, Schema} from 'effect';
import {useCallback, useMemo, useState} from 'react';
import {
  CursorSchema,
  type Snapshot,
  type TaskAnnotation,
  TaskAnnotationSchema,
  type TaskAnnotations,
  type TaskStatus
} from '../contracts';
import type {SessionFamily} from '../session-families';

export const MAX_TASK_NOTE_CHARS = 4096;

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

const TaskAnnotationResponseSchema = Schema.Struct({
  workspaceId: Schema.String,
  taskId: Schema.String,
  annotation: Schema.NullOr(TaskAnnotationSchema),
  revision: CursorSchema
});
const TaskAnnotationResponseJSON = Schema.fromJsonString(TaskAnnotationResponseSchema);

interface LocalAnnotationOverlay {
  readonly workspaceId: string;
  readonly baseAnnotations: TaskAnnotations | undefined;
  readonly entries: Readonly<Record<string, TaskAnnotation | null>>;
}

/** One local API command carrying the task identity and edited annotation. */
interface TaskAnnotationWrite {
  readonly taskId: string;
  readonly status: TaskStatus | null;
  readonly note: string;
  readonly field?: 'status' | 'note' | undefined;
}

/** Send only the field edited by one view, preserving its sibling on the server. */
function annotationRequestBody(input: TaskAnnotationWrite) {
  if (input.field === 'status') return {taskId: input.taskId, status: input.status};
  if (input.field === 'note') return {taskId: input.taskId, note: input.note};
  return {taskId: input.taskId, status: input.status, note: input.note};
}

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

/**
 * Persist one task annotation update through Ishiban's local HTTP API.
 * @param input Canonical root identity, selected status, and user note.
 * @returns The validated saved annotation, or null when cleared.
 * @throws Error When the HTTP request fails or returns a mismatched payload.
 * @example
 * await persistTaskAnnotation({taskId: 'root-1', status: 'blocked', note: 'Waiting on upstream PR'});
 */
export async function persistTaskAnnotation(
  input: TaskAnnotationWrite
): Promise<{annotation: TaskAnnotation | null; revision: number}> {
  const response = await fetch('/api/v1/task-annotations', {
    method: 'PUT',
    headers: {'content-type': 'application/json'},
    body: JSON.stringify(annotationRequestBody(input))
  });
  if (!response.ok) {
    throw new Error('Could not save task annotation.');
  }
  const text = await response.text();
  const decoded = Effect.runSync(Schema.decodeUnknownEffect(TaskAnnotationResponseJSON)(text));
  if (decoded.taskId !== input.taskId) {
    throw new Error('Received annotation response for a different task.');
  }
  return {annotation: decoded.annotation, revision: decoded.revision};
}

/** Resolve a demo edit against the last saved fields before creating a record. */
function demoAnnotationFields(input: TaskAnnotationWrite, previous: TaskAnnotation | undefined) {
  if (input.field === 'status') return {status: input.status, note: previous?.note ?? ''};
  if (input.field === 'note') return {status: previous?.status ?? null, note: input.note};
  return {status: input.status, note: input.note};
}

/** Merge only the edited demo field, matching the live API's partial-save rule. */
function buildDemoAnnotation(input: TaskAnnotationWrite, previous: TaskAnnotation | undefined): TaskAnnotation | null {
  const {status, note} = demoAnnotationFields(input, previous);
  const cleanNote = note.trim();
  if (status === null && cleanNote.length === 0) {
    return null;
  }
  return {
    status,
    note: cleanNote,
    updatedAt: new Date().toISOString()
  };
}

/** Deliver a live save to the board store or its local overlay fallback. */
function deliverLiveSave(
  taskId: string,
  annotation: TaskAnnotation | null,
  revision: number,
  callbacks: {
    onAnnotationSaved: ((id: string, saved: TaskAnnotation | null, savedRevision: number) => void) | undefined;
    recordOverlay: (id: string, saved: TaskAnnotation | null) => void;
  }
): void {
  if (callbacks.onAnnotationSaved) callbacks.onAnnotationSaved(taskId, annotation, revision);
  else callbacks.recordOverlay(taskId, annotation);
}

/** Merge authoritative snapshot annotations with local demo or optimistic saves. */
function mergeAnnotations(
  base: TaskAnnotations | undefined,
  overlay: LocalAnnotationOverlay,
  workspaceId: string
): TaskAnnotations {
  const entries = new Map<string, TaskAnnotation>(Object.entries(base ?? {}));
  const isCurrentOverlay = overlay.workspaceId === workspaceId && overlay.baseAnnotations === base;
  if (!isCurrentOverlay) {
    return Object.fromEntries(entries);
  }
  for (const [taskId, value] of Object.entries(overlay.entries)) {
    if (value === null) {
      entries.delete(taskId);
    } else {
      entries.set(taskId, value);
    }
  }
  return Object.fromEntries(entries);
}

/** Callback persisting one task's status enumeration and note text. */
export type SaveTaskAnnotation = (
  taskId: TaskAnnotationWrite['taskId'],
  status: TaskAnnotationWrite['status'],
  note: TaskAnnotationWrite['note'],
  field?: TaskAnnotationWrite['field']
) => Promise<TaskAnnotation | null>;

/** Board-level annotation state and save callback shared across views and inspector. */
export interface TaskAnnotationsController {
  readonly annotations: Readonly<Record<string, TaskAnnotation>>;
  readonly saveError: string;
  readonly clearSaveError: () => void;
  readonly saveAnnotation: SaveTaskAnnotation;
}

/**
 * Manage persistent task annotations for live mode and local-only edits for demo mode.
 * @param snapshot Current workspace snapshot containing server-persisted annotations.
 * @param onAnnotationSaved Optional callback updating the external live board store.
 * @returns Effective annotation map, save handler, and latest save error message.
 * @example
 * const controller = useTaskAnnotations(snapshot, onAnnotationChange);
 */
export function useTaskAnnotations(
  snapshot: Snapshot,
  onAnnotationSaved?: (taskId: string, annotation: TaskAnnotation | null, revision?: number) => void
): TaskAnnotationsController {
  const [overlay, setOverlay] = useState<LocalAnnotationOverlay>({
    workspaceId: snapshot.workspaceId,
    baseAnnotations: snapshot.taskAnnotations,
    entries: {}
  });
  const [saveError, setSaveError] = useState('');
  const isDemo = snapshot.collector.state === 'demo';
  const annotations = useMemo(
    () => mergeAnnotations(snapshot.taskAnnotations, overlay, snapshot.workspaceId),
    [overlay, snapshot.taskAnnotations, snapshot.workspaceId]
  );
  const recordOverlay = useCallback(
    (taskId: string, saved: TaskAnnotation | null) => {
      setOverlay((previous) => {
        const isSameBase =
          previous.workspaceId === snapshot.workspaceId && previous.baseAnnotations === snapshot.taskAnnotations;
        const entries = isSameBase ? {...previous.entries, [taskId]: saved} : {[taskId]: saved};
        return {workspaceId: snapshot.workspaceId, baseAnnotations: snapshot.taskAnnotations, entries};
      });
    },
    [snapshot.taskAnnotations, snapshot.workspaceId]
  );
  const saveAnnotation = useCallback(
    async (
      taskId: string,
      status: TaskStatus | null,
      note: string,
      field?: 'status' | 'note'
    ): Promise<TaskAnnotation | null> => {
      setSaveError('');
      try {
        if (isDemo) {
          const saved = buildDemoAnnotation({taskId, status, note, field}, annotationForTask(annotations, taskId));
          recordOverlay(taskId, saved);
          return saved;
        }
        const {annotation, revision} = await persistTaskAnnotation({taskId, status, note, field});
        deliverLiveSave(taskId, annotation, revision, {onAnnotationSaved, recordOverlay});
        return annotation;
      } catch (error) {
        setSaveError(error instanceof Error ? error.message : 'Could not save task annotation.');
        throw error;
      }
    },
    [annotations, isDemo, onAnnotationSaved, recordOverlay]
  );
  const clearSaveError = useCallback(() => setSaveError(''), []);
  return {annotations, saveError, clearSaveError, saveAnnotation};
}
