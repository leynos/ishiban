/** @file Check annotation events through the controlled live browser stream. */
import {expect} from 'bun:test';
import {Effect} from 'effect';
import {TestClock} from 'effect/testing';
import type {BoardStore} from '../src/board-feed';
import type {Snapshot, TaskAnnotation} from '../src/contracts';
import {firstSession, requireSnapshot} from './board-fixtures';
import {ControlledEventSource} from './controlled-event-source';

interface AnnotationScenario {
  readonly store: BoardStore;
  readonly initial: Snapshot;
  readonly source: ControlledEventSource;
}

interface AnnotationUpdateFrame {
  readonly workspaceId: string;
  readonly taskId: string;
  readonly annotation: TaskAnnotation | null;
  readonly revision: number;
}

interface AnnotationBaselineFrame {
  readonly workspaceId: string;
  readonly annotations: Readonly<Record<string, TaskAnnotation>>;
  readonly revision: number;
}

/** Deliver one typed annotation update or baseline without a journal cursor. */
function sendAnnotation(
  source: ControlledEventSource,
  name: 'annotation' | 'annotation_baseline',
  payload: AnnotationUpdateFrame | AnnotationBaselineFrame
): void {
  source.dispatchEvent(new MessageEvent(name, {data: JSON.stringify(payload), lastEventId: ''}));
}

/** Build the workspace-scoped SSE row payload used by the stream checks. */
function annotationPayload(workspaceId: string, taskId: string, annotation: TaskAnnotation, revision: number) {
  return {workspaceId, taskId, annotation, revision};
}

/** Read one displayed note after the fixture has loaded a snapshot. */
function noteFor(store: BoardStore, taskId: string): string | undefined {
  return requireSnapshot(store).taskAnnotations?.[taskId]?.note;
}

/** Check that an older stream frame cannot replace a newer displayed row. */
function expectOlderUpdateIgnored(
  source: ControlledEventSource,
  store: BoardStore,
  stale: ReturnType<typeof annotationPayload>,
  expected: {readonly note: string; readonly revision: number}
): void {
  sendAnnotation(source, 'annotation', stale);
  expect(noteFor(store, stale.taskId)).toBe(expected.note);
  expect(requireSnapshot(store).taskAnnotationRevision).toBe(expected.revision);
}

/**
 * Require workspace identity and stream revision before accepting a row.
 * @param store Board projection receiving stream updates.
 * @param initial First loaded workspace snapshot.
 * @param source Controlled first EventSource connection.
 * @returns A synchronous assertion effect for the annotation listener.
 * @example
 * await withLiveStream(checkMatchingAnnotations);
 */
export function checkMatchingAnnotations({store, initial, source}: AnnotationScenario): Effect.Effect<void> {
  return Effect.sync(() => {
    const taskId = firstSession(initial).sessionId;
    const annotation: TaskAnnotation = {status: 'blocked', note: 'Waiting', updatedAt: '2026-12-09T20:40:00Z'};
    sendAnnotation(source, 'annotation', annotationPayload(initial.workspaceId, taskId, annotation, 2));
    expect(noteFor(store, taskId)).toBe('Waiting');
    sendAnnotation(source, 'annotation', annotationPayload('foreign', taskId, {...annotation, note: 'Foreign'}, 3));
    expectOlderUpdateIgnored(
      source,
      store,
      annotationPayload(initial.workspaceId, taskId, {...annotation, note: 'Old'}, 1),
      {note: 'Waiting', revision: 2}
    );
    expect(requireSnapshot(store).cursor).toBe(initial.cursor);
  });
}

/**
 * Recover authoritative rows after reconnect, then reject an older event.
 * @param store Board projection receiving stream updates.
 * @param initial First loaded workspace snapshot.
 * @param source Controlled first EventSource connection.
 * @returns An assertion effect driven by the test clock.
 * @throws {Error} When reconnect does not open another controlled stream.
 * @example
 * await withLiveStream(checkReconnectBaseline);
 */
export function checkReconnectBaseline({store, initial, source}: AnnotationScenario): Effect.Effect<void> {
  return Effect.gen(function* () {
    const taskId = firstSession(initial).sessionId;
    const saved: TaskAnnotation = {status: 'prioritized', note: 'Recovered', updatedAt: '2026-12-09T20:40:00Z'};
    sendAnnotation(
      source,
      'annotation',
      annotationPayload(initial.workspaceId, taskId, {...saved, note: 'Before reconnect'}, 2)
    );
    store.annotation(initial.workspaceId, taskId, saved, 4);
    expect(noteFor(store, taskId)).toBe('Recovered');
    source.readyState = source.CLOSED;
    source.dispatchEvent(new Event('error'));
    yield* TestClock.adjust('1 second');
    const next = ControlledEventSource.instances[1];
    if (!next) throw new Error('Reconnect must open another stream.');
    expect(noteFor(store, taskId)).toBe('Recovered');
    expect(requireSnapshot(store).taskAnnotationRevision).toBe(4);
    sendAnnotation(next, 'annotation_baseline', {
      workspaceId: initial.workspaceId,
      annotations: {[taskId]: saved},
      revision: 5
    });
    expect(noteFor(store, taskId)).toBe('Recovered');
    expectOlderUpdateIgnored(
      next,
      store,
      annotationPayload(initial.workspaceId, taskId, {...saved, note: 'Stale'}, 4),
      {note: 'Recovered', revision: 5}
    );
  });
}
