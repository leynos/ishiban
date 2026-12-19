/** @file Check pure annotation merges and injected annotation transport dependencies. */
import {expect, it} from 'bun:test';
import type {TaskAnnotation} from '../src/contracts';
import {buildDemoAnnotation, persistTaskAnnotation} from '../src/ui/task-annotation-api';
import {mergeAnnotationEdit, normalizeAnnotationEdit} from '../src/ui/task-annotation-model';

const saved: TaskAnnotation = {
  status: 'blocked',
  note: 'Saved note',
  updatedAt: '2026-12-09T20:00:00Z'
};

it('merges only the edited field and retains its sibling', () => {
  expect(mergeAnnotationEdit({status: 'prioritized', note: 'Unsaved draft', field: 'status'}, saved)).toEqual({
    status: 'prioritized',
    note: 'Saved note'
  });
  expect(mergeAnnotationEdit({status: 'prioritized', note: '  New note  ', field: 'note'}, saved)).toEqual({
    status: 'blocked',
    note: '  New note  '
  });
  expect(mergeAnnotationEdit({status: null}, saved)).toEqual({status: null, note: 'Saved note'});
});

it('normalizes fields and clears empty demo records in the pure model', () => {
  expect(normalizeAnnotationEdit({status: 'blocked', note: '  Pinned  '})).toEqual({
    status: 'blocked',
    note: 'Pinned'
  });
  expect(normalizeAnnotationEdit({status: 'prioritized', note: 'Unsaved draft', field: 'status'}, saved)).toEqual({
    status: 'prioritized',
    note: 'Saved note'
  });
  expect(normalizeAnnotationEdit({status: null, note: '   '}, saved)).toBeNull();
});

it('stamps demo annotations from the injected clock instead of the wall clock', () => {
  const annotation = buildDemoAnnotation({taskId: 'task-1', status: 'blocked', note: '  Pinned  '}, undefined, {
    fetch: async () => new Response('unused'),
    clock: () => new Date('2026-12-19T12:34:56Z')
  });
  expect(annotation).toEqual({
    status: 'blocked',
    note: 'Pinned',
    updatedAt: '2026-12-19T12:34:56.000Z'
  });
});

it('persists annotations through the injected fetch transport', async () => {
  let requestedUrl = '';
  const annotation: TaskAnnotation = {
    status: 'blocked',
    note: 'Saved through transport',
    updatedAt: '2026-12-19T12:00:00Z'
  };
  const result = await persistTaskAnnotation(
    {taskId: 'task-1', status: 'blocked', note: 'Saved through transport', field: 'status'},
    {
      fetch: async (input, init) => {
        requestedUrl = String(input);
        expect(init?.method).toBe('PUT');
        expect(init?.body).toBe(JSON.stringify({taskId: 'task-1', status: 'blocked'}));
        return Response.json({workspaceId: 'ws', taskId: 'task-1', annotation, revision: 4});
      },
      clock: () => new Date(0)
    }
  );
  expect(requestedUrl).toBe('/api/v1/task-annotations');
  expect(result).toEqual({annotation, revision: 4});
});

it('returns null when a demo save clears every field', () => {
  expect(
    buildDemoAnnotation({taskId: 'task-1', status: null, note: '   '}, saved, {
      fetch: async () => new Response('unused'),
      clock: () => new Date('2026-12-19T12:34:56Z')
    })
  ).toBeNull();
});
