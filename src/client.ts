/** @file Adapt the HTTP snapshot and scoped event stream to an Ishiban board feed. */
import {Effect, Schedule, Schema} from 'effect';
import type {BoardFeed, BoardReceiver} from './board-feed';
import type {JournalChange, JournalRejection} from './board-transitions';
import {CollectorSchema, CursorSchema, SessionSchema, SnapshotSchema, TaskAnnotationSchema} from './contracts';

const SessionEvent = Schema.Struct({
  cursor: CursorSchema,
  workspaceId: Schema.String,
  sessionId: Schema.String,
  projection: SessionSchema
});
const CollectorEvent = Schema.Struct({cursor: CursorSchema, workspaceId: Schema.String, projection: CollectorSchema});
const AnnotationEvent = Schema.Struct({
  workspaceId: Schema.String,
  taskId: Schema.String,
  annotation: Schema.NullOr(TaskAnnotationSchema),
  revision: CursorSchema
});
const AnnotationBaseline = Schema.Struct({
  workspaceId: Schema.String,
  annotations: Schema.Record(Schema.String, TaskAnnotationSchema),
  revision: CursorSchema
});
const SessionJSON = Schema.fromJsonString(SessionEvent);
const CollectorJSON = Schema.fromJsonString(CollectorEvent);
const AnnotationJSON = Schema.fromJsonString(AnnotationEvent);
const AnnotationBaselineJSON = Schema.fromJsonString(AnnotationBaseline);
const SnapshotJSON = Schema.fromJsonString(SnapshotSchema);

/** Fetch a validated snapshot; for example, reject an HTML proxy error page. */
const fetchSnapshot = Effect.fn('ishiban.snapshot')(function* (store: BoardReceiver) {
  const body = yield* Effect.tryPromise({
    try: async (signal) => {
      store.beginSnapshot?.();
      const response = await fetch('/api/v1/snapshot', {signal, cache: 'no-store'});
      if (!response.ok) throw new Error('Snapshot unavailable');
      return response.text();
    },
    catch: () => new Error('Snapshot unavailable')
  });
  return yield* Schema.decodeUnknownEffect(SnapshotJSON)(body);
});

/**
 * Follow the board until disposed; for example, return this from a React effect.
 * @param store Destination for validated snapshots, projections, and health.
 * @returns A cancellation function that closes the EventSource and fetch.
 */
export const liveFeed: BoardFeed = (store) => Effect.runCallback(liveConnection(store));

/**
 * Describe the scoped browser connection as an Effect owned by its caller.
 * @param store Projection state and visible transport health.
 * @returns A cancellable snapshot-and-event connection with scheduled recovery.
 * @example
 * Effect.runCallback(liveConnection(createBoardStore()));
 */
export function liveConnection(store: BoardReceiver) {
  return Effect.gen(function* () {
    const snapshot = yield* fetchSnapshot(store);
    store.replace(snapshot);
    const source = yield* Effect.acquireRelease(
      Effect.sync(() => new EventSource(`/api/v1/events?after=${snapshot.cursor}`)),
      (connection) => Effect.sync(() => connection.close())
    );
    yield* listen(source, store);
  }).pipe(
    Effect.scoped,
    Effect.tapError(() => Effect.sync(() => store.status('Reconnecting'))),
    Effect.retry({schedule: Schedule.spaced('1 second')})
  );
}

/** Decode each browser event synchronously before another cursor can arrive. */
function listener<A>(schema: Schema.Codec<A, string>, malformed: () => void, apply: (value: A, id: string) => void) {
  const decode = Schema.decodeUnknownEffect(schema);
  return (event: MessageEvent<string>) => {
    Effect.runSync(
      decode(event.data).pipe(
        Effect.match({
          onFailure: malformed,
          onSuccess: (value) => apply(value, event.lastEventId)
        })
      )
    );
  };
}

type ReplayFailure = JournalRejection | 'malformed' | 'cursor_mismatch' | 'reset_required';

/** Register scoped listeners; for example, malformed data forces a fresh snapshot. */
function listen(source: EventSource, store: BoardReceiver) {
  return Effect.callback<void, Error>((resume) => {
    const recover = (reason: ReplayFailure) => {
      // A foreign frame can contain arbitrary identifiers. Report only a fixed category.
      console.warn('board.replay', reason);
      resume(Effect.fail(new Error(reason)));
    };
    const recoveryHandler = (reason: ReplayFailure) => () => recover(reason);
    const malformed = recoveryHandler('malformed');
    const reset = recoveryHandler('reset_required');
    const journalListener = <A>(schema: Schema.Codec<A, string>, change: (value: A) => JournalChange) =>
      listener(schema, malformed, (value, id) => deliver(id, change(value), store, recover));
    const observation = journalListener(SessionJSON, (value) => ({...value, kind: 'session'}));
    const health = journalListener(CollectorJSON, (value) => ({...value, kind: 'collector'}));
    const annotation = listener(AnnotationJSON, malformed, (value) => store.streamAnnotation(value));
    const annotationBaseline = listener(AnnotationBaselineJSON, malformed, (value) =>
      store.annotationBaseline(value.workspaceId, value.annotations, value.revision)
    );
    const opened = () => store.status('Connected');
    const failed = () => {
      if (source.readyState === EventSource.CLOSED) {
        resume(Effect.fail(new Error('Event stream closed')));
        return;
      }
      store.status('Reconnecting');
    };
    source.addEventListener('observation', observation);
    source.addEventListener('source', health);
    source.addEventListener('annotation', annotation);
    source.addEventListener('annotation_baseline', annotationBaseline);
    source.addEventListener('reset_required', reset);
    source.addEventListener('open', opened);
    source.addEventListener('error', failed);
    return Effect.sync(() => {
      source.removeEventListener('observation', observation);
      source.removeEventListener('source', health);
      source.removeEventListener('annotation', annotation);
      source.removeEventListener('annotation_baseline', annotationBaseline);
      source.removeEventListener('reset_required', reset);
      source.removeEventListener('open', opened);
      source.removeEventListener('error', failed);
    });
  });
}

/** Check the transport cursor before accepting application replay decisions. */
function deliver(
  id: string,
  change: JournalChange,
  store: BoardReceiver,
  recover: (reason: ReplayFailure) => void
): void {
  if (id !== String(change.cursor)) return recover('cursor_mismatch');
  const result = store.journal(change);
  if (!result.ok) recover(result.reason);
}
