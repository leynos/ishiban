/** @file Compose task-annotation model and transport into board React state. */
import {useCallback, useMemo, useState} from 'react';
import type {Snapshot, TaskAnnotation, TaskAnnotations, TaskStatus} from '../contracts';
import {
  buildDemoAnnotation,
  createTaskAnnotationTransport,
  persistTaskAnnotation,
  type TaskAnnotationTransport
} from './task-annotation-api';
import {annotationForTask, type SaveTaskAnnotation, type TaskAnnotationWrite} from './task-annotation-model';

interface LocalAnnotationOverlay {
  readonly workspaceId: string;
  readonly baseAnnotations: TaskAnnotations | undefined;
  readonly entries: Readonly<Record<string, TaskAnnotation | null>>;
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
 * @param transport Optional injected fetch and clock used by tests or callers.
 * @returns Effective annotation map, save handler, and latest save error message.
 * @example
 * const controller = useTaskAnnotations(snapshot, onAnnotationChange);
 */
export function useTaskAnnotations(
  snapshot: Snapshot,
  onAnnotationSaved?: (taskId: string, annotation: TaskAnnotation | null, revision?: number) => void,
  transport?: Partial<TaskAnnotationTransport>
): TaskAnnotationsController {
  const activeTransport = useMemo(() => createTaskAnnotationTransport(transport), [transport]);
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
      const input: TaskAnnotationWrite = {taskId, status, note, field};
      try {
        if (isDemo) {
          const saved = buildDemoAnnotation(input, annotationForTask(annotations, taskId), activeTransport);
          recordOverlay(taskId, saved);
          return saved;
        }
        const {annotation, revision} = await persistTaskAnnotation(input, activeTransport);
        deliverLiveSave(taskId, annotation, revision, {onAnnotationSaved, recordOverlay});
        return annotation;
      } catch (error) {
        setSaveError(error instanceof Error ? error.message : 'Could not save task annotation.');
        throw error;
      }
    },
    [activeTransport, annotations, isDemo, onAnnotationSaved, recordOverlay]
  );
  const clearSaveError = useCallback(() => setSaveError(''), []);
  return {annotations, saveError, clearSaveError, saveAnnotation};
}
