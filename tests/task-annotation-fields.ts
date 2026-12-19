/** @file Merge partial annotation edits in the unit and Chromium fixtures. */
import type {Session, Snapshot, TaskAnnotation, TaskStatus} from '../src/contracts';
import {normalizeAnnotationEdit} from '../src/ui/task-annotation-model';
import {createBoardSnapshot, firstSession, followingSnapshot} from './board-fixtures';

/**
 * Put two separately annotated members under one selected family mark.
 * @param annotations Saved task records keyed by their original session IDs.
 * @param includeSibling Whether to include one unannotated family member.
 * @returns One snapshot with the joined family and supplied records.
 * @example
 * familyAnnotationSnapshot({child: savedChild}).sessions.length; // 2
 */
export function familyAnnotationSnapshot(annotations: Snapshot['taskAnnotations'], includeSibling = false): Snapshot {
  const base = firstSession(createBoardSnapshot());
  const parent = {
    ...base,
    sessionId: 'parent',
    parentSessionId: null,
    title: 'Parent task',
    source: 'persisted' as const
  };
  const child = {
    ...base,
    sessionId: 'child',
    parentSessionId: 'parent',
    title: 'Child task',
    source: 'persisted' as const
  };
  const sibling = {...child, sessionId: 'sibling', title: 'Sibling task'};
  return {
    ...followingSnapshot(includeSibling ? [parent, child, sibling] : [parent, child]),
    taskAnnotations: annotations
  };
}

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
  const fields = normalizeAnnotationEdit(edit, previous);
  return fields === null ? {status: null, cleanNote: ''} : {status: fields.status, cleanNote: fields.note};
}

/**
 * Build one live snapshot with a single observed task.
 * @param annotations Optional initial notes and statuses.
 * @returns A workspace containing only task-alpha.
 * @example annotationSnapshot().sessions.length // 1
 */
export function annotationSnapshot(annotations?: Snapshot['taskAnnotations']): Snapshot {
  const base: Session = {
    ...firstSession(createBoardSnapshot()),
    sessionId: 'task-alpha',
    title: 'Wire Radix task menu',
    repoFullName: 'leynos/ishiban',
    stage: 'building',
    state: 'running',
    source: 'persisted',
    latestTurn: null
  };
  return {...followingSnapshot([base]), taskAnnotations: annotations};
}
