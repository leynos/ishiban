/** @file Scoped Effect transport and an external immutable board store. */
import {Effect, Schedule, Schema} from 'effect';
import {AnnotationRevisions} from './annotation-revisions';
import {
  CollectorSchema,
  CursorSchema,
  type Session,
  SessionSchema,
  type Snapshot,
  SnapshotSchema,
  type TaskAnnotation,
  TaskAnnotationSchema
} from './contracts';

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

export interface BoardState {
  readonly snapshot: Snapshot | undefined;
  readonly connection: string;
}
export interface BoardStore {
  readonly subscribe: (listener: () => void) => () => void;
  readonly getSnapshot: () => BoardState;
  readonly replace: (snapshot: Snapshot) => void;
  readonly status: (connection: string) => void;
  readonly session: (cursor: number, projection: Session) => void;
  readonly collector: (cursor: number, projection: typeof CollectorSchema.Type) => void;
  readonly activity: (workspaceId: string, session: Session) => void;
  readonly activityNotice: (workspaceId: string, sessionId: string, revision: number, message: string) => void;
  readonly annotation: (
    workspaceId: string,
    taskId: string,
    annotation: TaskAnnotation | null,
    revision?: number
  ) => void;
  readonly streamAnnotation: (
    workspaceId: string,
    taskId: string,
    annotation: TaskAnnotation | null,
    revision: number
  ) => void;
  readonly annotationBaseline: (
    workspaceId: string,
    annotations: Readonly<Record<string, TaskAnnotation>>,
    revision: number
  ) => void;
}

interface ActivityNoticeUpdate {
  readonly workspaceId: string;
  readonly sessionId: string;
  readonly revision: number;
  readonly message: string;
}

interface AnnotationChange {
  readonly workspaceId: string;
  readonly taskId: string;
  readonly annotation: TaskAnnotation | null;
  readonly revision: number | undefined;
  readonly source: 'response' | 'stream';
}

interface AnnotationReplacement {
  readonly annotations: Snapshot['taskAnnotations'];
  readonly revision: number;
  readonly hasRevision: boolean;
}

/** Reset annotation ordering when a replacement snapshot switches workspaces. */
function resetAnnotationReplacement(tracker: AnnotationRevisions, snapshot: Snapshot): AnnotationReplacement {
  const revision = snapshot.taskAnnotationRevision ?? 0;
  tracker.reset(revision);
  return {
    annotations: snapshot.taskAnnotations,
    revision,
    hasRevision: snapshot.taskAnnotationRevision !== undefined
  };
}

/** Decide whether a replacement snapshot carries annotation revision evidence. */
function replacementHasRevision(previous: Snapshot, snapshot: Snapshot, currentRevision: number): boolean {
  return (
    snapshot.taskAnnotationRevision !== undefined ||
    previous.taskAnnotationRevision !== undefined ||
    currentRevision > 0
  );
}

/** Merge replacement annotations while preserving newer acknowledged writes. */
function mergeReplacementAnnotations(
  tracker: AnnotationRevisions,
  previous: Snapshot,
  snapshot: Snapshot,
  currentRevision: number
): AnnotationReplacement {
  const incomingRevision = snapshot.taskAnnotationRevision ?? 0;
  const merged = tracker.baseline(snapshot.taskAnnotations ?? {}, previous.taskAnnotations, incomingRevision);
  const hasRevision = replacementHasRevision(previous, snapshot, currentRevision);
  if (merged === undefined) {
    return {annotations: previous.taskAnnotations, revision: currentRevision, hasRevision};
  }
  const isAbsent = snapshot.taskAnnotations === undefined && Object.keys(merged).length === 0;
  return {
    annotations: isAbsent ? undefined : merged,
    revision: Math.max(currentRevision, incomingRevision),
    hasRevision
  };
}

/** Reconcile replacement snapshot annotations with ordered accepted evidence. */
function reconcileReplacementAnnotations(
  tracker: AnnotationRevisions,
  previous: Snapshot,
  snapshot: Snapshot,
  currentRevision: number
): AnnotationReplacement {
  if (previous.workspaceId !== snapshot.workspaceId) {
    return resetAnnotationReplacement(tracker, snapshot);
  }
  return mergeReplacementAnnotations(tracker, previous, snapshot, currentRevision);
}

/** Apply reconciled annotations without inventing absent snapshot fields. */
function applyReplacementAnnotations(snapshot: Snapshot, replacement: AnnotationReplacement): Snapshot {
  const hasAnnotations = replacement.annotations !== undefined || snapshot.taskAnnotations !== undefined;
  if (hasAnnotations && replacement.hasRevision) {
    return {
      ...snapshot,
      taskAnnotations: replacement.annotations,
      taskAnnotationRevision: replacement.revision
    };
  }
  if (hasAnnotations) return {...snapshot, taskAnnotations: replacement.annotations};
  if (replacement.hasRevision) return {...snapshot, taskAnnotationRevision: replacement.revision};
  return snapshot;
}

/**
 * Create the React external store; for example, replace it with one snapshot.
 * @param schedule Notification scheduler; browsers can coalesce on animation frames.
 * @returns An immutable projection store with stable subscription functions.
 */
export function createBoardStore(schedule: (notify: () => void) => void = queueMicrotask): BoardStore {
  let current: BoardState = {snapshot: undefined, connection: 'Connecting'};
  let annotationRevision = 0;
  const annotationRevisions = new AnnotationRevisions();
  const listeners = new Set<() => void>();
  let isPending = false;
  const publish = (value: BoardState) => {
    current = value;
    if (isPending) return;
    isPending = true;
    schedule(() => {
      isPending = false;
      for (const listener of listeners) listener();
    });
  };
  const update = (cursor: number, change: (snapshot: Snapshot) => Snapshot) => {
    if (!current.snapshot || cursor <= current.snapshot.cursor) return;
    publish({...current, snapshot: {...change(current.snapshot), cursor}});
  };
  const commitAnnotation = ({workspaceId, taskId, annotation, revision, source}: AnnotationChange) => {
    const currentSnapshot = current.snapshot;
    if (currentSnapshot?.workspaceId !== workspaceId) return;
    if (revision !== undefined && !annotationRevisions.accept(taskId, revision, source)) return;
    const snapshot = withAnnotation(currentSnapshot, taskId, annotation);
    if (revision !== undefined) annotationRevision = Math.max(annotationRevision, revision);
    publish({...current, snapshot: {...snapshot, taskAnnotationRevision: annotationRevision}});
  };
  return {
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    getSnapshot: () => current,
    replace: (snapshot) => {
      const previous = current.snapshot;
      const baseSnapshot = retainActivity(previous, snapshot);
      if (!previous) {
        annotationRevision = snapshot.taskAnnotationRevision ?? 0;
        annotationRevisions.reset(annotationRevision);
        publish({snapshot: baseSnapshot, connection: 'Connected'});
        return;
      }
      const replacement = reconcileReplacementAnnotations(annotationRevisions, previous, snapshot, annotationRevision);
      annotationRevision = replacement.revision;
      publish({snapshot: applyReplacementAnnotations(baseSnapshot, replacement), connection: 'Connected'});
    },
    status: (connection) => publish({...current, connection}),
    session: (cursor, projection) =>
      update(cursor, (snapshot) => ({
        ...snapshot,
        sessions: replaceSession(snapshot.sessions, projection)
      })),
    collector: (cursor, projection) => update(cursor, (snapshot) => ({...snapshot, collector: projection})),
    activity: (workspaceId, session) => {
      const snapshot = withActivity(current.snapshot, workspaceId, session);
      if (snapshot) publish({...current, snapshot});
    },
    activityNotice: (workspaceId, sessionId, revision, message) => {
      const snapshot = withActivityNotice(current.snapshot, {workspaceId, sessionId, revision, message});
      if (snapshot) publish({...current, snapshot});
    },
    annotation: (workspaceId, taskId, annotation, revision) =>
      commitAnnotation({workspaceId, taskId, annotation, revision, source: 'response'}),
    streamAnnotation: (workspaceId, taskId, annotation, revision) =>
      commitAnnotation({workspaceId, taskId, annotation, revision, source: 'stream'}),
    annotationBaseline: (workspaceId, annotations, revision) => {
      if (current.snapshot?.workspaceId !== workspaceId) return;
      const merged = annotationRevisions.baseline(annotations, current.snapshot.taskAnnotations, revision);
      if (!merged) return;
      annotationRevision = Math.max(annotationRevision, revision);
      publish({
        ...current,
        snapshot: {...current.snapshot, taskAnnotations: merged, taskAnnotationRevision: annotationRevision}
      });
    }
  };
}

/** Update one snapshot after the caller validates its workspace and revision. */
function withAnnotation(snapshot: Snapshot, taskId: string, annotation: TaskAnnotation | null): Snapshot {
  const entries = new Map<string, TaskAnnotation>(Object.entries(snapshot.taskAnnotations ?? {}));
  if (annotation === null) {
    entries.delete(taskId);
  } else {
    entries.set(taskId, annotation);
  }
  return {...snapshot, taskAnnotations: Object.fromEntries(entries)};
}

/** Apply ephemeral activity only to a matching unknown revision; for example, reject a late response. */
function withActivity(snapshot: Snapshot | undefined, workspaceId: string, session: Session): Snapshot | undefined {
  if (!snapshot) return undefined;
  if (snapshot.workspaceId !== workspaceId) return undefined;
  const previous = snapshot.sessions.find((item) => item.sessionId === session.sessionId);
  if (!previous) return undefined;
  if (previous.state !== 'unknown') return undefined;
  if (previous.lastEventId !== session.lastEventId) return undefined;
  if (session.state === 'unknown') return undefined;
  return {...snapshot, sessions: replaceSession(snapshot.sessions, {...session, activitySource: 'lazy'})};
}

/** Attach a local transfer notice only to the unresolved revision that requested it. */
function withActivityNotice(snapshot: Snapshot | undefined, update: ActivityNoticeUpdate): Snapshot | undefined {
  if (!snapshot) return undefined;
  if (snapshot.workspaceId !== update.workspaceId) return undefined;
  const session = snapshot.sessions.find((item) => item.sessionId === update.sessionId);
  if (!session) return undefined;
  if (session.state !== 'unknown') return undefined;
  if (session.lastEventId !== update.revision) return undefined;
  return {
    ...snapshot,
    sessions: replaceSession(snapshot.sessions, {...session, activityNotice: update.message})
  };
}

/** Decide whether an unknown real refresh may inherit local activity; e.g., reject a newer execution watermark. */
function shouldCarryActivity(previous: Session | undefined, next: Session): previous is Session {
  if (!previous) return false;
  if (previous.activitySource !== 'lazy') return false;
  return isContinuingUnknownActivity(previous, next);
}

/** Share the execution boundary used by runtime evidence and transfer notices. */
function isContinuingUnknownActivity(previous: Session, next: Session): boolean {
  if (next.state !== 'unknown') return false;
  if (next.removed) return false;
  if (next.source === 'demo') return false;
  return (next.lastActivityEventId ?? 0) <= (previous.lastActivityEventId ?? 0);
}

/** Keep a transfer notice through metadata-only refreshes; an execution watermark clears it. */
function retainedActivityNotice(previous: Session | undefined, next: Session): string | undefined {
  const message = previous?.activityNotice;
  if (!message) return undefined;
  if (!isContinuingUnknownActivity(previous, next)) return undefined;
  return message;
}

/** Preserve last-read activity through real unknowns; for example, keep a failed mark on reconnect. */
function retainedActivityState(previous: Session, next: Session): Session['state'] {
  if (previous.state !== 'idle' && previous.state !== 'awaiting_background') return previous.state;
  return next.hasBackgroundTask === true ? 'awaiting_background' : 'idle';
}

/** Preserve last-read activity through real unknowns; for example, keep a failed mark on reconnect. */
function carryActivity(previous: Session | undefined, next: Session): Session {
  if (!shouldCarryActivity(previous, next)) {
    const message = retainedActivityNotice(previous, next);
    return message === undefined ? next : {...next, activityNotice: message};
  }
  return {
    ...next,
    state: retainedActivityState(previous, next),
    latestTurn: previous.latestTurn,
    activeTurns: previous.activeTurns,
    activeTurnCount: previous.activeTurnCount,
    activeTurnsTruncated: previous.activeTurnsTruncated,
    activeTurnsRevision: previous.activeTurnsRevision,
    lastObservedAt: previous.lastObservedAt,
    source: previous.source,
    freshness: previous.freshness,
    lastActivityEventId: next.lastActivityEventId ?? previous.lastActivityEventId,
    activitySource: 'lazy'
  };
}

/** Retain browser-local reads in the same workspace; for example, a collector refresh is not new execution evidence. */
function retainActivity(previous: Snapshot | undefined, next: Snapshot): Snapshot {
  if (previous?.workspaceId !== next.workspaceId) return next;
  const sessions = new Map(previous.sessions.map((session) => [session.sessionId, session]));
  return {...next, sessions: next.sessions.map((session) => carryActivity(sessions.get(session.sessionId), session))};
}

/** Replace a projection by identity; for example, append a newly seen session. */
function replaceSession(sessions: readonly Session[], next: Session): readonly Session[] {
  const existing = sessions.some((session) => session.sessionId === next.sessionId);
  if (!existing) return [...sessions, next];
  return sessions.map((session) => (session.sessionId === next.sessionId ? carryActivity(session, next) : session));
}

/** Fetch a validated snapshot; for example, reject an HTML proxy error page. */
const fetchSnapshot = Effect.fn('ishiban.snapshot')(function* () {
  const body = yield* Effect.tryPromise({
    try: async (signal) => {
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
export function startLive(store: BoardStore): () => void {
  return Effect.runCallback(liveConnection(store));
}

/**
 * Describe the scoped browser connection as an Effect owned by its caller.
 * @param store Projection state and visible transport health.
 * @returns A cancellable snapshot-and-event connection with scheduled recovery.
 * @example
 * Effect.runCallback(liveConnection(createBoardStore()));
 */
export function liveConnection(store: BoardStore) {
  return Effect.gen(function* () {
    const snapshot = yield* fetchSnapshot();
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

/** Register scoped listeners; for example, malformed data forces a fresh snapshot. */
function listen(source: EventSource, store: BoardStore) {
  return Effect.callback<void, Error>((resume) => {
    const malformed = () => resume(Effect.fail(new Error('Invalid event or reset required')));
    const observation = (event: MessageEvent<string>) => {
      const decode = Schema.decodeUnknownEffect(SessionJSON)(event.data).pipe(
        Effect.match({
          onFailure: malformed,
          onSuccess: (value) => applySession(event.lastEventId, value, store, malformed)
        })
      );
      Effect.runSync(decode);
    };
    const health = (event: MessageEvent<string>) => {
      Effect.runSync(
        Schema.decodeUnknownEffect(CollectorJSON)(event.data).pipe(
          Effect.match({
            onFailure: malformed,
            onSuccess: (value) => {
              if (isCurrentEvent(event.lastEventId, value, store)) store.collector(value.cursor, value.projection);
              else malformed();
            }
          })
        )
      );
    };
    const annotation = (event: MessageEvent<string>) => {
      Effect.runSync(
        Schema.decodeUnknownEffect(AnnotationJSON)(event.data).pipe(
          Effect.match({
            onFailure: malformed,
            onSuccess: (value) => {
              if (value.workspaceId === store.getSnapshot().snapshot?.workspaceId) {
                store.streamAnnotation(value.workspaceId, value.taskId, value.annotation, value.revision);
              }
            }
          })
        )
      );
    };
    const annotationBaseline = (event: MessageEvent<string>) => {
      Effect.runSync(
        Schema.decodeUnknownEffect(AnnotationBaselineJSON)(event.data).pipe(
          Effect.match({
            onFailure: malformed,
            onSuccess: (value) => store.annotationBaseline(value.workspaceId, value.annotations, value.revision)
          })
        )
      );
    };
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
    source.addEventListener('reset_required', malformed);
    source.addEventListener('open', opened);
    source.addEventListener('error', failed);
    return Effect.sync(() => {
      source.removeEventListener('observation', observation);
      source.removeEventListener('source', health);
      source.removeEventListener('annotation', annotation);
      source.removeEventListener('annotation_baseline', annotationBaseline);
      source.removeEventListener('reset_required', malformed);
      source.removeEventListener('open', opened);
      source.removeEventListener('error', failed);
    });
  });
}

/** Reject mismatched event cursors rather than silently losing replay position. */
function applySession(id: string, event: typeof SessionEvent.Type, store: BoardStore, malformed: () => void) {
  if (!isCurrentEvent(id, event, store) || event.sessionId !== event.projection.sessionId) {
    malformed();
    return;
  }
  store.session(event.cursor, event.projection);
}

/** Verify workspace and replay identity against the current snapshot. */
function isCurrentEvent(id: string, event: {cursor: number; workspaceId: string}, store: BoardStore): boolean {
  if (id !== String(event.cursor)) return false;
  return event.workspaceId === store.getSnapshot().snapshot?.workspaceId;
}
