/** @file Preserve annotation identity through feed replacement and family joins. */
import {afterEach, expect, it} from 'bun:test';
import {fireEvent, render, screen, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {createBoardStore} from '../src/board-feed';
import {Board} from '../src/ui/board';
import {additionalAnnotationsForFamily, annotationForFamily} from '../src/ui/task-annotation-model';
import {firstSession, requireSnapshot} from './board-fixtures';
import {cleanupAnnotationView, installAnnotationFetchMock} from './task-annotation-fetch-fixture';
import {annotationSnapshot, familyAnnotationSnapshot} from './task-annotation-fields';

afterEach(cleanupAnnotationView);

it('applies BoardStore annotation updates without advancing the observation cursor', () => {
  const store = createBoardStore((notify) => notify());
  const base = annotationSnapshot();
  store.replace(base);
  const beforeCursor = requireSnapshot(store).cursor;

  store.annotation('foreign-workspace', 'task-alpha', {
    status: 'blocked',
    note: 'Ignored foreign write',
    updatedAt: '2026-12-09T20:10:00Z'
  });
  expect(requireSnapshot(store).taskAnnotations).toBeUndefined();

  store.annotation(base.workspaceId, 'task-alpha', {
    status: 'blocked',
    note: 'Synced over SSE',
    updatedAt: '2026-12-09T20:11:00Z'
  });
  const updated = requireSnapshot(store);
  expect(updated.cursor).toBe(beforeCursor);
  expect(updated.taskAnnotations).toEqual({
    'task-alpha': {status: 'blocked', note: 'Synced over SSE', updatedAt: '2026-12-09T20:11:00Z'}
  });

  store.annotation(base.workspaceId, 'task-alpha', null);
  const cleared = requireSnapshot(store);
  expect(cleared.cursor).toBe(beforeCursor);
  expect(cleared.taskAnnotations).toEqual({});
});

it('ignores a delayed save or SSE update after a newer annotation revision, including clears', () => {
  const store = createBoardStore((notify) => notify());
  const base = annotationSnapshot();
  store.replace(base);
  const newer = {status: 'blocked' as const, note: 'Newer', updatedAt: '2026-12-09T20:11:00Z'};
  const older = {status: 'prioritized' as const, note: 'Older', updatedAt: '2026-12-09T20:10:00Z'};
  store.annotation(base.workspaceId, 'task-alpha', newer, 2);
  store.annotation(base.workspaceId, 'task-alpha', older, 1);
  expect(requireSnapshot(store).taskAnnotations?.['task-alpha']).toEqual(newer);
  store.annotation(base.workspaceId, 'task-alpha', null, 3);
  store.annotation(base.workspaceId, 'task-alpha', newer, 2);
  expect(requireSnapshot(store).taskAnnotations?.['task-alpha']).toBeUndefined();
});

it('accepts an older queued SSE event for a different task after a newer local response', () => {
  const store = createBoardStore((notify) => notify());
  const base = annotationSnapshot();
  store.replace(base);
  const savedA = {status: 'blocked' as const, note: 'First task', updatedAt: '2026-12-09T20:12:00Z'};
  const savedB = {status: 'prioritized' as const, note: 'Second task', updatedAt: '2026-12-09T20:11:00Z'};

  store.annotation(base.workspaceId, 'task-alpha', savedA, 2);
  store.annotation(base.workspaceId, 'task-beta', savedB, 1);

  expect(requireSnapshot(store).taskAnnotations).toEqual({'task-alpha': savedA, 'task-beta': savedB});
});

it('ignores inherited object properties when looking up task annotations', () => {
  const base = firstSession(annotationSnapshot());
  for (const taskId of ['constructor', 'toString', '__proto__']) {
    const session = {...base, sessionId: taskId, parentSessionId: null};
    const family = {
      rootId: taskId,
      context: session,
      activity: session,
      members: [session],
      recencyIncomplete: false,
      recencyBudgetLimited: false
    };
    expect(annotationForFamily(family, {})).toEqual({taskId, annotation: undefined});
    expect(additionalAnnotationsForFamily(family, {}, 'other')).toEqual([]);
  }
});

it('keeps an acknowledged child note across a same-workspace snapshot replacement', () => {
  const store = createBoardStore((notify) => notify());
  const base = annotationSnapshot();
  store.replace(base);
  const saved = {status: 'blocked' as const, note: 'Saved during reconnect', updatedAt: '2026-12-09T20:20:00Z'};
  store.annotation(base.workspaceId, 'task-alpha', saved, 4);

  const older = {...base, cursor: base.cursor + 1, taskAnnotations: {}, taskAnnotationRevision: 2};
  store.replace(older);
  expect(requireSnapshot(store).taskAnnotations?.['task-alpha']).toEqual(saved);
  expect(requireSnapshot(store).taskAnnotationRevision).toBe(4);

  const newer = {...base, cursor: base.cursor + 2, taskAnnotations: {}, taskAnnotationRevision: 5};
  store.replace(newer);
  expect(requireSnapshot(store).taskAnnotations).toEqual({});
  expect(requireSnapshot(store).taskAnnotationRevision).toBe(5);
});

/** Render the child alone until its parent arrives on the same feed. */
function orphanView(note: string) {
  const family = familyAnnotationSnapshot({child: {status: 'blocked', note, updatedAt: '2026-12-09T20:11:00Z'}});
  const orphan = {...family, sessions: family.sessions.slice(1)};
  const view = render(<Board connection="Connected" snapshot={orphan} />);
  return () => view.rerender(<Board connection="Connected" snapshot={family} />);
}

it('keeps an orphan child note draft when its parent joins the family', async () => {
  installAnnotationFetchMock();
  const user = userEvent.setup();
  const joinFamily = orphanView('Saved child note');
  await user.click(screen.getByRole('button', {name: /Child task/u}));
  const inspector = await screen.findByRole('complementary', {name: 'Session inspector'});
  const noteField = within(inspector).getByLabelText<HTMLTextAreaElement>('Note');
  await user.clear(noteField);
  await user.type(noteField, 'Unsaved child draft');

  joinFamily();

  const updatedInspector = screen.getByRole('complementary', {name: 'Session inspector'});
  expect(within(updatedInspector).getByLabelText<HTMLTextAreaElement>('Note').value).toBe('Unsaved child draft');
});

it('retains an orphan annotation and edit target when its parent joins the family', async () => {
  const calls = installAnnotationFetchMock();
  const joinFamily = orphanView('Follow child');
  expect(screen.getByRole('button', {name: /Child task/u}).getAttribute('data-task-status')).toBe('blocked');

  joinFamily();
  const mark = screen.getByRole('button', {name: /Parent task/u});
  expect(mark.getAttribute('data-task-status')).toBe('blocked');
  fireEvent.contextMenu(mark);
  await userEvent.setup().click(await screen.findByRole('menuitemradio', {name: 'Prioritized'}));
  expect(calls.at(-1)?.taskId).toBe('child');
});

it('prefers an annotated new root while preserving the former root record', () => {
  const childNote = {status: 'blocked' as const, note: 'Child note', updatedAt: '2026-12-09T20:11:00Z'};
  const parentNote = {status: 'prioritized' as const, note: 'Parent note', updatedAt: '2026-12-09T20:12:00Z'};
  const family = familyAnnotationSnapshot({parent: parentNote, child: childNote});
  render(<Board connection="Connected" snapshot={family} />);
  expect(screen.getByRole('button', {name: /Parent task/u}).getAttribute('data-task-status')).toBe('prioritized');
});
