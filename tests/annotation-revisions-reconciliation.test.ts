/** @file Verify annotation reconciliation handles prototype-named task identifiers safely. */
import {expect, it} from 'bun:test';
import {type BoardStore, createBoardStore} from '../src/board-feed';
import type {Snapshot, TaskAnnotation} from '../src/contracts';
import {createBoardSnapshot, requireSnapshot} from './board-fixtures';

const PROTOTYPE_TASK_IDS = ['constructor', 'toString', '__proto__'] as const;
const WORKSPACE = 'reconciliation-workspace';
const SAVED: TaskAnnotation = {
  status: 'blocked',
  note: 'Saved note',
  updatedAt: '2026-12-09T20:40:00Z'
};

type ReconciliationAction = 'clear' | 'save';
type ReconciliationTarget = 'baseline' | 'snapshot replacement';

interface ReconciliationCase {
  readonly taskId: string;
  readonly action: ReconciliationAction;
  readonly target: ReconciliationTarget;
}

const RECONCILIATION_CASES = PROTOTYPE_TASK_IDS.flatMap((taskId) =>
  (['clear', 'save'] as const).flatMap((action) =>
    (['baseline', 'snapshot replacement'] as const).map((target) => ({taskId, action, target}))
  )
);

/** Build one snapshot at an explicit annotation revision for replacement tests. */
function snapshotWith(annotations: Snapshot['taskAnnotations'], revision: number, cursorOffset: number): Snapshot {
  const base = createBoardSnapshot();
  return {
    ...base,
    workspaceId: WORKSPACE,
    cursor: base.cursor + cursorOffset,
    taskAnnotations: annotations,
    taskAnnotationRevision: revision
  };
}

/** Give one annotation row an own task key, including prototype property names. */
function annotationsWith(taskId: string): Snapshot['taskAnnotations'] {
  return Object.fromEntries([[taskId, SAVED]]);
}

/** Read current stored annotations, requiring the test store to be populated. */
function storedAnnotations(store: BoardStore): Snapshot['taskAnnotations'] {
  return requireSnapshot(store).taskAnnotations;
}

/** Assert own-property safety for one reconciled annotation map. */
function expectReconciled(store: BoardStore, {taskId, action}: ReconciliationCase): void {
  const annotations = storedAnnotations(store) ?? {};
  expect(Object.keys(annotations)).toEqual(action === 'save' ? [taskId] : []);
  expect(Object.hasOwn(annotations, taskId)).toBe(action === 'save');
  if (action === 'save') expect(annotations[taskId]).toEqual(SAVED);
  expect(Object.getPrototypeOf(annotations)).toBe(Object.prototype);
}

/** Apply one local response then an older baseline or snapshot replacement. */
function reconcile(store: BoardStore, {taskId, action, target}: ReconciliationCase): void {
  store.replace(snapshotWith(action === 'clear' ? annotationsWith(taskId) : undefined, 0, 0));
  store.annotation(WORKSPACE, taskId, action === 'clear' ? null : SAVED, 5);
  if (target === 'baseline') store.annotationBaseline(WORKSPACE, {}, 4);
  else store.replace(snapshotWith({}, 4, 1));
}

it.each(RECONCILIATION_CASES)('reconciles $action for $taskId across an older $target', (testCase) => {
  const store = createBoardStore((notify) => notify());
  reconcile(store, testCase);
  expectReconciled(store, testCase);
});
