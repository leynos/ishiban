/** @file Emulate the annotation PUT route for board and draft component tests. */
import {cleanup} from '@testing-library/react';
import {Schema} from 'effect';
import {TaskStatusSchema, type TaskAnnotation, type TaskStatus} from '../src/contracts';
import {mergeAnnotationFields} from './task-annotation-fields';

const OptionalStatusSchema = Schema.optional(Schema.NullOr(TaskStatusSchema));
const PutPayloadSchema = Schema.Struct({
  taskId: Schema.String,
  status: OptionalStatusSchema,
  note: Schema.optional(Schema.String)
});
const PutPayloadJSON = Schema.fromJsonString(PutPayloadSchema);

interface RecordedPutCall {
  readonly taskId: string;
  readonly status?: TaskStatus | null | undefined;
  readonly note?: string | undefined;
}

export const fixtureAnnotations = new Map<string, TaskAnnotation>();
let fixtureRevision = 0;

/** Merge one partial fixture write with the last saved annotation. */
function fixtureAnnotation(
  parsed: typeof PutPayloadSchema.Type,
  previous: TaskAnnotation | undefined
): TaskAnnotation | null {
  const {status, cleanNote} = mergeAnnotationFields(parsed, previous);
  const isCleared = status === null && cleanNote.length === 0;
  return isCleared ? null : {status, note: cleanNote, updatedAt: '2026-12-09T20:30:00Z'};
}

/** Merge one decoded annotation write into the fixture store and echo its response. */
function handlePutAnnotation(parsed: typeof PutPayloadSchema.Type): Response {
  const annotation = fixtureAnnotation(parsed, fixtureAnnotations.get(parsed.taskId));
  if (annotation) fixtureAnnotations.set(parsed.taskId, annotation);
  else fixtureAnnotations.delete(parsed.taskId);
  fixtureRevision += 1;
  return Response.json({workspaceId: 'leynos', taskId: parsed.taskId, annotation, revision: fixtureRevision});
}

/**
 * Return the standard absent inspector-detail response for fixture fetches.
 * @param url Request URL used to select a fixture control endpoint.
 * @returns A synthetic control response or a bounded 404 response.
 */
export function annotationControlFallback(url: string): Response {
  if (url.includes('/api/v1/session-agent')) {
    return Response.json({outcome: 'unavailable', agentType: null, configDisplayName: null});
  }
  if (url.includes('/api/v1/session-pull-requests')) {
    return Response.json({outcome: 'ok', pullRequests: [], stack: {}});
  }
  return new Response('Not found', {status: 404});
}

/** Options controlling annotation PUT fixture failures. */
export interface AnnotationFetchOptions {
  readonly failPut?: boolean;
}

/** Resolve a bounded fixture response without starting network requests. */
function resolveMockResponse(
  url: string,
  init: RequestInit | undefined,
  calls: RecordedPutCall[],
  failPut: boolean
): Response {
  if (url.endsWith('/api/v1/task-annotations') && init?.method === 'PUT') {
    const parsed = Schema.decodeUnknownSync(PutPayloadJSON)(String(init.body));
    calls.push(parsed);
    if (failPut) return new Response('Save failed', {status: 500});
    return handlePutAnnotation(parsed);
  }
  return annotationControlFallback(url);
}

/**
 * Install a typed fetch mock; each caller restores its own original fetch.
 *
 * @param initial - Annotations already saved when the board first renders.
 * @param options - Optional failure control for annotation PUT requests.
 * @returns The calls recorded from subsequent annotation PUT requests.
 */
export function installAnnotationFetchMock(
  initial?: Readonly<Record<string, TaskAnnotation>>,
  options: AnnotationFetchOptions = {}
): RecordedPutCall[] {
  const calls: RecordedPutCall[] = [];
  fixtureAnnotations.clear();
  fixtureRevision = 0;
  for (const [id, annotation] of Object.entries(initial ?? {})) fixtureAnnotations.set(id, annotation);
  globalThis.fetch = Object.assign(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input);
      return resolveMockResponse(url, init, calls, options.failPut ?? false);
    },
    {preconnect: () => {}}
  );
  return calls;
}

const originalFetch = globalThis.fetch;

/**
 * Release the mounted board and restore the test transport.
 * @returns Nothing after both fixtures have been reset.
 * @example afterEach(cleanupAnnotationView)
 */
export function cleanupAnnotationView(): void {
  cleanup();
  globalThis.fetch = originalFetch;
}
