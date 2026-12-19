/** @file Transport adapter for task-annotation HTTP saves and demo clocks. */
import {Effect, Schema} from 'effect';
import {CursorSchema, type TaskAnnotation, TaskAnnotationSchema} from '../contracts';
import {mergeAnnotationEdit, type TaskAnnotationWrite} from './task-annotation-model';

const TaskAnnotationResponseSchema = Schema.Struct({
  workspaceId: Schema.String,
  taskId: Schema.String,
  annotation: Schema.NullOr(TaskAnnotationSchema),
  revision: CursorSchema
});
const TaskAnnotationResponseJSON = Schema.fromJsonString(TaskAnnotationResponseSchema);

/** Narrow fetch signature used by the annotation transport. */
export type TaskAnnotationFetch = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

/** Browser dependencies injected into annotation transport calls. */
export interface TaskAnnotationTransport {
  readonly fetch: TaskAnnotationFetch;
  readonly clock: () => Date;
}

/**
 * Build one transport with deferred global fetch and wall clock defaults.
 * @param overrides Optional injected fetch or clock used by tests and callers.
 * @returns A transport that resolves live browser APIs at call time.
 */
export function createTaskAnnotationTransport(
  overrides: Partial<TaskAnnotationTransport> = {}
): TaskAnnotationTransport {
  return {
    fetch: overrides.fetch ?? ((input, init) => globalThis.fetch(input, init)),
    clock: overrides.clock ?? (() => new Date())
  };
}

/** Send only the field edited by one view, preserving its sibling on the server. */
function annotationRequestBody(input: TaskAnnotationWrite) {
  if (input.field === 'status') return {taskId: input.taskId, status: input.status};
  if (input.field === 'note') return {taskId: input.taskId, note: input.note};
  return {taskId: input.taskId, status: input.status, note: input.note};
}

/**
 * Persist one task annotation update through Ishiban's local HTTP API.
 * @param input Canonical root identity, selected status, and user note.
 * @param transport Injected fetch implementation and clock.
 * @returns The validated saved annotation, or null when cleared.
 * @throws Error When the HTTP request fails or returns a mismatched payload.
 * @example
 * await persistTaskAnnotation({taskId: 'root-1', status: 'blocked', note: 'Waiting on upstream PR'});
 */
export async function persistTaskAnnotation(
  input: TaskAnnotationWrite,
  transport: TaskAnnotationTransport = createTaskAnnotationTransport()
): Promise<{annotation: TaskAnnotation | null; revision: number}> {
  const response = await transport.fetch('/api/v1/task-annotations', {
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

/**
 * Merge only the edited demo field and stamp the record with the injected clock.
 * @param input Canonical root identity, selected status, and user note.
 * @param previous Previously saved annotation, when present.
 * @param transport Injected clock used for the deterministic timestamp.
 * @returns The updated annotation, or null when the edit clears the row.
 */
export function buildDemoAnnotation(
  input: TaskAnnotationWrite,
  previous: TaskAnnotation | undefined,
  transport: TaskAnnotationTransport = createTaskAnnotationTransport()
): TaskAnnotation | null {
  const {status, note} = mergeAnnotationEdit(input, previous);
  const cleanNote = note.trim();
  if (status === null && cleanNote.length === 0) {
    return null;
  }
  return {
    status,
    note: cleanNote,
    updatedAt: transport.clock().toISOString()
  };
}
