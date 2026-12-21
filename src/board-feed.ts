/** @file Define the board feed and own subscription-independent reconciliation state. */
import type {Session, Snapshot, TaskAnnotation} from './contracts';
import {AnnotationRevisions} from './annotation-revisions';
import {
  advanceJournal,
  retainActivity,
  withActivity,
  withActivityNotice,
  type ActivityNoticeUpdate,
  type JournalChange,
  type JournalResult
} from './board-transitions';

/** A rejected journal change requires a new baseline before more replay. */
export type BoardReceiver = Pick<
  BoardStore,
  'replace' | 'status' | 'journal' | 'streamAnnotation' | 'annotationBaseline'
> & {
  /** Signal each baseline attempt before reading it, including recovery retries. */
  readonly beginSnapshot?: () => void;
};

/** Connect a receiver and return the operation that stops all delivery. */
export type BoardFeed = (receiver: BoardReceiver) => () => void;

export interface BoardState {
  readonly snapshot: Snapshot | undefined;
  readonly connection: string;
}
export interface BoardStore {
  readonly subscribe: (listener: () => void) => () => void;
  readonly getSnapshot: () => BoardState;
  readonly replace: (snapshot: Snapshot) => void;
  readonly status: (connection: string) => void;
  readonly journal: (change: JournalChange) => JournalResult;
  readonly activity: (workspaceId: string, session: Session) => void;
  readonly activityNotice: (update: ActivityNoticeUpdate) => void;
  readonly annotation: (
    workspaceId: string,
    taskId: string,
    annotation: TaskAnnotation | null,
    revision?: number
  ) => void;
  readonly streamAnnotation: (change: StreamAnnotation) => void;
  readonly annotationBaseline: (
    workspaceId: string,
    annotations: Readonly<Record<string, TaskAnnotation>>,
    revision: number
  ) => void;
}

interface StreamAnnotation {
  readonly workspaceId: string;
  readonly taskId: string;
  readonly annotation: TaskAnnotation | null;
  readonly revision: number;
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
 * Create an observable store, for example to replay a feed in memory.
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
    journal: (change) => {
      const result = advanceJournal(current.snapshot, change);
      if (result.ok && result.snapshot !== current.snapshot) publish({...current, snapshot: result.snapshot});
      return result;
    },
    activity: (workspaceId, session) => {
      const snapshot = withActivity(current.snapshot, workspaceId, session);
      if (snapshot) publish({...current, snapshot});
    },
    activityNotice: (update) => {
      const snapshot = withActivityNotice(current.snapshot, update);
      if (snapshot) publish({...current, snapshot});
    },
    annotation: (workspaceId, taskId, annotation, revision) =>
      commitAnnotation({workspaceId, taskId, annotation, revision, source: 'response'}),
    streamAnnotation: (change) => commitAnnotation({...change, source: 'stream'}),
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
