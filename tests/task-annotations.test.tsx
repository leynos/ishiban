/** @file Verify task annotations, draft ownership, and board editing controls. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {createBoardStore} from '../src/client';
import {createDemoSnapshot} from '../src/demo';
import type {Session, Snapshot, TaskAnnotation} from '../src/contracts';
import {Board} from '../src/ui/board';
import {additionalAnnotationsForFamily, annotationForFamily} from '../src/ui/task-annotation-model';
import {createBoardSnapshot, firstSession, followingSnapshot, requireSnapshot} from './board-fixtures';
import {
  annotationControlFallback,
  fixtureAnnotations,
  installAnnotationFetchMock
} from './task-annotation-fetch-fixture';
import {familyAnnotationSnapshot} from './task-annotation-fields';

const originalFetch = globalThis.fetch;

afterEach(() => {
  cleanup();
  globalThis.fetch = originalFetch;
});

/** Build one deterministic live snapshot with a single observed task. */
function annotationSnapshot(annotations?: Snapshot['taskAnnotations']): Snapshot {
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

interface PendingAnnotationFetch {
  readonly isSaveRequested: () => boolean;
  readonly resolveSave: (response: Response) => void;
}

/** Install a fetch mock whose annotation PUT waits for an explicit response. */
function installPendingAnnotationFetch(): PendingAnnotationFetch {
  let resolveSave: ((response: Response) => void) | undefined;
  let saveRequested = false;
  globalThis.fetch = Object.assign(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.endsWith('/api/v1/task-annotations') && init?.method === 'PUT') {
        saveRequested = true;
        return await new Promise<Response>((resolve) => {
          resolveSave = resolve;
        });
      }
      return annotationControlFallback(url);
    },
    {preconnect: () => {}}
  );
  return {
    isSaveRequested: () => saveRequested,
    resolveSave: (response) => {
      if (!resolveSave) throw new Error('The save request was not pending.');
      resolveSave(response);
    }
  };
}

it('opens the Radix right-click menu to mark Blocked with an indicative halo and edit a persistent note', async () => {
  const calls = installAnnotationFetchMock();
  const user = userEvent.setup();
  render(<Board connection="Connected" snapshot={annotationSnapshot()} />);

  const mark = screen.getByRole('button', {name: /Wire Radix task menu/u});
  expect(mark.getAttribute('data-task-status')).toBeNull();

  fireEvent.contextMenu(mark);
  const blockedOption = await screen.findByRole('menuitemradio', {name: 'Blocked'});
  await user.click(blockedOption);

  await waitFor(() => {
    expect(mark.getAttribute('data-task-status')).toBe('blocked');
  });
  expect(mark.getAttribute('aria-label')).toContain('status: Blocked');
  expect(mark.querySelector('[data-session-update-pulse]')).toBeNull();
  expect(calls).toEqual([{taskId: 'task-alpha', status: 'blocked'}]);

  fireEvent.contextMenu(mark);
  const addNoteItem = await screen.findByRole('menuitem', {name: 'Add note…'});
  await user.click(addNoteItem);

  const dialog = await screen.findByRole('dialog');
  const noteInput = within(dialog).getByLabelText('Note');
  await user.type(noteInput, 'Blocked on upstream PR #42');
  await user.click(within(dialog).getByRole('button', {name: 'Save note'}));

  await waitFor(() => {
    expect(screen.queryByRole('dialog')).toBeNull();
  });
  expect(mark.getAttribute('data-has-note')).toBe('true');
  expect(mark.getAttribute('aria-label')).toContain('has note');
  expect(calls.at(-1)).toEqual({
    taskId: 'task-alpha',
    note: 'Blocked on upstream PR #42'
  });
});

it('views and edits both task status and note inside the docked inspector', async () => {
  const user = userEvent.setup();
  const initialAnnotations = {
    'task-alpha': {
      status: 'blocked' as const,
      note: 'Initial blocker note',
      updatedAt: '2026-12-09T20:00:00Z'
    }
  };
  const calls = installAnnotationFetchMock(initialAnnotations);
  render(<Board connection="Connected" snapshot={annotationSnapshot(initialAnnotations)} />);

  const mark = screen.getByRole('button', {name: /Wire Radix task menu/u});
  expect(mark.getAttribute('data-task-status')).toBe('blocked');
  await user.click(mark);

  const inspector = await screen.findByRole('complementary', {name: 'Session inspector'});
  const statusSelect = within(inspector).getByLabelText<HTMLSelectElement>('Status');
  const noteTextarea = within(inspector).getByLabelText<HTMLTextAreaElement>('Note');
  expect(statusSelect.value).toBe('blocked');
  expect(noteTextarea.value).toBe('Initial blocker note');

  await user.clear(noteTextarea);
  await user.type(noteTextarea, 'Unsaved investigation');
  await user.selectOptions(statusSelect, 'prioritized');
  await waitFor(() => {
    expect(mark.getAttribute('data-task-status')).toBe('prioritized');
  });
  expect(mark.getAttribute('aria-label')).toContain('status: Prioritized');
  expect(inspector.querySelector('.task-status-badge--prioritized')?.textContent).toBe('Prioritized');
  expect(calls.at(-1)).toEqual({
    taskId: 'task-alpha',
    status: 'prioritized'
  });
  expect(noteTextarea.value).toBe('Unsaved investigation');
  expect(fixtureAnnotations.get('task-alpha')?.note).toBe('Initial blocker note');

  await user.selectOptions(statusSelect, 'none');
  await waitFor(() => {
    expect(mark.getAttribute('data-task-status')).toBeNull();
  });
  expect(calls.at(-1)).toEqual({
    taskId: 'task-alpha',
    status: null
  });

  await user.clear(noteTextarea);
  await user.type(noteTextarea, 'Unblocked after review');
  await user.click(within(inspector).getByRole('button', {name: 'Save note'}));

  await waitFor(() => {
    expect(within(inspector).getByText('Note saved.')).toBeTruthy();
  });
  expect(calls.at(-1)).toEqual({
    taskId: 'task-alpha',
    note: 'Unblocked after review'
  });
});

it('keeps the docked inspector open when Escape closes the note dialog', async () => {
  installAnnotationFetchMock();
  const user = userEvent.setup();
  render(<Board connection="Connected" snapshot={annotationSnapshot()} />);

  const mark = screen.getByRole('button', {name: /Wire Radix task menu/u});
  await user.click(mark);
  expect(await screen.findByRole('complementary', {name: 'Session inspector'})).toBeTruthy();

  fireEvent.contextMenu(mark);
  await user.click(await screen.findByRole('menuitem', {name: 'Add note…'}));
  expect(await screen.findByRole('dialog')).toBeTruthy();

  await user.keyboard('{Escape}');
  await waitFor(() => {
    expect(screen.queryByRole('dialog')).toBeNull();
  });
  expect(screen.getByRole('complementary', {name: 'Session inspector'})).toBeTruthy();
});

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

it('keeps an orphan child note draft when its parent joins the family', async () => {
  installAnnotationFetchMock();
  const user = userEvent.setup();
  const child = {
    ...firstSession(annotationSnapshot()),
    sessionId: 'child',
    parentSessionId: 'parent',
    title: 'Child task'
  };
  const parent = {...child, sessionId: 'parent', parentSessionId: null, title: 'Parent task'};
  const note = {status: 'blocked' as const, note: 'Saved child note', updatedAt: '2026-12-09T20:11:00Z'};
  const snapshot = {...followingSnapshot([child]), taskAnnotations: {child: note}};
  const rendered = render(<Board connection="Connected" snapshot={snapshot} />);
  await user.click(screen.getByRole('button', {name: /Child task/u}));
  const inspector = await screen.findByRole('complementary', {name: 'Session inspector'});
  const noteField = within(inspector).getByLabelText<HTMLTextAreaElement>('Note');
  await user.clear(noteField);
  await user.type(noteField, 'Unsaved child draft');

  rendered.rerender(<Board connection="Connected" snapshot={{...snapshot, sessions: [parent, child]}} />);

  const updatedInspector = screen.getByRole('complementary', {name: 'Session inspector'});
  expect(within(updatedInspector).getByLabelText<HTMLTextAreaElement>('Note').value).toBe('Unsaved child draft');
});

it('retains an orphan annotation and edit target when its parent joins the family', async () => {
  const calls = installAnnotationFetchMock();
  const child = {
    ...firstSession(annotationSnapshot()),
    sessionId: 'child',
    parentSessionId: 'parent',
    title: 'Child task'
  };
  const parent = {...child, sessionId: 'parent', parentSessionId: null, title: 'Parent task'};
  const note = {status: 'blocked' as const, note: 'Follow child', updatedAt: '2026-12-09T20:11:00Z'};
  const snapshot = {...followingSnapshot([child]), taskAnnotations: {child: note}};
  const rendered = render(<Board connection="Connected" snapshot={snapshot} />);
  expect(screen.getByRole('button', {name: /Child task/u}).getAttribute('data-task-status')).toBe('blocked');

  rendered.rerender(<Board connection="Connected" snapshot={{...snapshot, sessions: [parent, child]}} />);
  const mark = screen.getByRole('button', {name: /Parent task/u});
  expect(mark.getAttribute('data-task-status')).toBe('blocked');
  fireEvent.contextMenu(mark);
  await userEvent.setup().click(await screen.findByRole('menuitemradio', {name: 'Prioritized'}));
  expect(calls.at(-1)?.taskId).toBe('child');
});

it('prefers an annotated new root while preserving the former root record', () => {
  const child = {
    ...firstSession(annotationSnapshot()),
    sessionId: 'child',
    parentSessionId: 'parent',
    title: 'Child task'
  };
  const parent = {...child, sessionId: 'parent', parentSessionId: null, title: 'Parent task'};
  const childNote = {status: 'blocked' as const, note: 'Child note', updatedAt: '2026-12-09T20:11:00Z'};
  const parentNote = {status: 'prioritized' as const, note: 'Parent note', updatedAt: '2026-12-09T20:12:00Z'};
  render(
    <Board
      connection="Connected"
      snapshot={{...followingSnapshot([parent, child]), taskAnnotations: {child: childNote, parent: parentNote}}}
    />
  );
  const mark = screen.getByRole('button', {name: /Parent task/u});
  expect(mark.getAttribute('data-task-status')).toBe('prioritized');
});

it('exposes both former-root annotations in the inspector after their families merge', async () => {
  installAnnotationFetchMock();
  const child = {
    ...firstSession(annotationSnapshot()),
    sessionId: 'child',
    parentSessionId: 'parent',
    title: 'Child task'
  };
  const sibling = {...child, sessionId: 'sibling', title: 'Sibling task'};
  const parent = {...child, sessionId: 'parent', parentSessionId: null, title: 'Parent task'};
  const snapshot = {
    ...followingSnapshot([parent, child, sibling]),
    taskAnnotations: {
      child: {status: 'blocked' as const, note: 'Child blocker', updatedAt: '2026-12-09T20:11:00Z'},
      sibling: {status: 'prioritized' as const, note: 'Sibling follow-up', updatedAt: '2026-12-09T20:12:00Z'}
    }
  };
  render(<Board connection="Connected" snapshot={snapshot} />);
  await userEvent.setup().click(screen.getByRole('button', {name: /Parent task/u}));

  const inspector = await screen.findByRole('complementary', {name: 'Session inspector'});
  expect(within(inspector).getByDisplayValue('Child blocker')).toBeTruthy();
  expect(within(inspector).getByDisplayValue('Sibling follow-up')).toBeTruthy();
});

const parentNote: TaskAnnotation = {status: 'blocked', note: 'Parent saved', updatedAt: '2026-12-09T20:11:00Z'};
const childNote: TaskAnnotation = {status: 'prioritized', note: 'Child saved', updatedAt: '2026-12-09T20:12:00Z'};

/** Locate the primary editor without mistaking a secondary member's note for it. */
function primaryEditor(inspector: HTMLElement): HTMLElement {
  const heading = within(inspector).getByRole('heading', {name: 'Task status & note'});
  const section = heading.closest('section');
  if (!section) throw new Error('The primary annotation editor is missing');
  return section;
}

it('omits an unannotated sibling from inspector editors', async () => {
  installAnnotationFetchMock();
  render(
    <Board connection="Connected" snapshot={familyAnnotationSnapshot({parent: parentNote, child: childNote}, true)} />
  );
  await userEvent.setup().click(screen.getByRole('button', {name: /Parent task/u}));
  const inspector = await screen.findByRole('complementary', {name: 'Session inspector'});
  expect(within(inspector).getByRole('heading', {name: /Child task \(child\)/u})).toBeTruthy();
  expect(within(inspector).queryByRole('heading', {name: /Sibling task \(sibling\)/u})).toBeNull();
});

type EditorKind = 'inspector' | 'dialog';

/** Open the original parent's editor through either supported user path. */
async function openParentEditor(kind: EditorKind): Promise<HTMLElement> {
  const mark = screen.getByRole('button', {name: /Parent task/u});
  if (kind === 'inspector') {
    await userEvent.setup().click(mark);
    return screen.findByRole('complementary', {name: 'Session inspector'});
  }
  fireEvent.contextMenu(mark);
  await userEvent.setup().click(await screen.findByRole('menuitem', {name: 'Edit note…'}));
  return screen.findByRole('dialog');
}

/** Keep the inspector's primary form distinct from secondary family editors. */
function noteEditor(surface: HTMLElement, kind: EditorKind): HTMLElement {
  return kind === 'inspector' ? primaryEditor(surface) : surface;
}

it.each(['inspector', 'dialog'] as const)('keeps a %s draft bound to the original task', async (kind) => {
  const writes = installAnnotationFetchMock();
  const user = userEvent.setup();
  const snapshot = familyAnnotationSnapshot({parent: parentNote, child: childNote});
  const view = render(<Board connection="Connected" snapshot={snapshot} />);
  const surface = await openParentEditor(kind);
  const note = within(noteEditor(surface, kind)).getByLabelText<HTMLTextAreaElement>('Note');
  const draft = kind === 'inspector' ? 'Unsaved parent investigation' : 'Unsaved parent dialog';
  await user.clear(note);
  await user.type(note, draft);

  view.rerender(<Board connection="Connected" snapshot={{...snapshot, taskAnnotations: {child: childNote}}} />);

  expect(within(noteEditor(surface, kind)).getByDisplayValue(draft)).toBeTruthy();
  expect(writes).toHaveLength(0);
  await user.click(within(noteEditor(surface, kind)).getByRole('button', {name: 'Save note'}));
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(writes[0]).toEqual({taskId: 'parent', note: draft});
  if (kind === 'inspector') expect(within(surface).getByDisplayValue('Child saved')).toBeTruthy();
});

it('keeps a secondary dirty note after status-only clear removes its saved record', async () => {
  const writes = installAnnotationFetchMock();
  const user = userEvent.setup();
  const emptyChild: TaskAnnotation = {status: 'blocked', note: '', updatedAt: '2026-12-09T20:12:00Z'};
  render(<Board connection="Connected" snapshot={familyAnnotationSnapshot({parent: parentNote, child: emptyChild})} />);
  await user.click(screen.getByRole('button', {name: /Parent task/u}));
  const inspector = await screen.findByRole('complementary', {name: 'Session inspector'});
  const heading = within(inspector).getByRole('heading', {name: /Child task \(child\)/u});
  const section = heading.closest('section');
  if (!section) throw new Error('The child annotation editor is missing');
  await user.type(within(section).getByLabelText('Note'), 'Unsaved child investigation');
  await user.selectOptions(within(section).getByLabelText('Status'), 'none');

  await waitFor(() => expect(writes).toHaveLength(1));
  expect(writes[0]).toEqual({taskId: 'child', status: null});
  expect(within(inspector).getByDisplayValue('Unsaved child investigation')).toBeTruthy();
  await user.click(within(section).getByRole('button', {name: 'Save note'}));
  await waitFor(() => expect(writes).toHaveLength(2));
  expect(writes[1]).toEqual({taskId: 'child', note: 'Unsaved child investigation'});
});

it('keeps a draft note unsaved when a demo inspector changes only the status', async () => {
  const base = createDemoSnapshot();
  const sample = base.sessions[0];
  if (!sample) throw new Error('Expected a demo session');
  const session = {...sample, sessionId: 'demo-note', title: 'Demo note task'};
  const snapshot = {
    ...base,
    sessions: [session],
    taskAnnotations: {
      'demo-note': {status: 'blocked' as const, note: 'Saved note', updatedAt: '2026-12-09T20:11:00Z'}
    }
  };
  const user = userEvent.setup();
  render(<Board connection="demo" snapshot={snapshot} />);
  await user.click(screen.getByRole('button', {name: /Demo note task/u}));

  const inspector = await screen.findByRole('complementary', {name: 'Session inspector'});
  const note = within(inspector).getByLabelText<HTMLTextAreaElement>('Note');
  const status = within(inspector).getByLabelText<HTMLSelectElement>('Status');
  await user.clear(note);
  await user.type(note, 'Unsaved investigation');
  await user.selectOptions(status, 'prioritized');

  expect(status.value).toBe('prioritized');
  expect(note.value).toBe('Unsaved investigation');
  expect(within(inspector).getByRole<HTMLButtonElement>('button', {name: 'Save note'}).disabled).toBe(false);
});
it('keeps a newer note dialog open when an earlier dismissed save finishes', async () => {
  const first = {
    ...firstSession(annotationSnapshot()),
    sessionId: 'task-a',
    parentSessionId: null,
    title: 'Task A'
  };
  const second = {...first, sessionId: 'task-b', title: 'Task B'};
  const snapshot = followingSnapshot([first, second]);
  const pending = installPendingAnnotationFetch();
  const user = userEvent.setup();
  render(<Board connection="Connected" snapshot={snapshot} />);

  const taskAMark = screen.getByRole('button', {name: /Task A/u});
  fireEvent.contextMenu(taskAMark);
  await user.click(await screen.findByRole('menuitem', {name: 'Add note…'}));
  const firstDialog = await screen.findByRole('dialog');
  await user.type(within(firstDialog).getByLabelText('Note'), 'First note');
  await user.click(within(firstDialog).getByRole('button', {name: 'Save note'}));
  await waitFor(() => expect(pending.isSaveRequested()).toBe(true));
  await user.keyboard('{Escape}');
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

  fireEvent.contextMenu(screen.getByRole('button', {name: /Task B/u}));
  await user.click(await screen.findByRole('menuitem', {name: 'Add note…'}));
  const secondDialog = await screen.findByRole('dialog');
  const secondNote = within(secondDialog).getByLabelText<HTMLTextAreaElement>('Note');
  await user.type(secondNote, 'Second draft');

  pending.resolveSave(
    Response.json({
      workspaceId: snapshot.workspaceId,
      taskId: 'task-a',
      annotation: {status: null, note: 'First note', updatedAt: '2026-12-09T20:30:00Z', revision: 1},
      revision: 1
    })
  );
  await waitFor(() => expect(taskAMark.getAttribute('data-has-note')).toBe('true'));
  expect(screen.getByRole('dialog')).toBe(secondDialog);
  expect(secondNote.value).toBe('Second draft');
});

it('keeps the note dialog open with the draft and controls after a save failure', async () => {
  installAnnotationFetchMock(undefined, {failPut: true});
  const user = userEvent.setup();
  render(<Board connection="Connected" snapshot={annotationSnapshot()} />);

  const mark = screen.getByRole('button', {name: /Wire Radix task menu/u});
  fireEvent.contextMenu(mark);
  await user.click(await screen.findByRole('menuitem', {name: 'Add note…'}));
  const dialog = await screen.findByRole('dialog');
  const noteInput = within(dialog).getByLabelText<HTMLTextAreaElement>('Note');
  await user.type(noteInput, 'Draft survives a failed save');
  await user.click(within(dialog).getByRole('button', {name: 'Save note'}));

  const alert = await within(dialog).findByRole('alert');
  expect(alert.textContent).toBe('Could not save task annotation.');
  expect(screen.getByRole('dialog')).toBe(dialog);
  expect(noteInput.value).toBe('Draft survives a failed save');
  expect(noteInput.disabled).toBe(false);
  expect(within(dialog).getByRole<HTMLButtonElement>('button', {name: 'Save note'}).disabled).toBe(false);
  expect(within(dialog).getByRole<HTMLButtonElement>('button', {name: 'Cancel'}).disabled).toBe(false);
});

it('keeps the inspector draft and restores controls after a save failure', async () => {
  const calls = installAnnotationFetchMock(undefined, {failPut: true});
  const user = userEvent.setup();
  render(<Board connection="Connected" snapshot={annotationSnapshot()} />);

  const mark = screen.getByRole('button', {name: /Wire Radix task menu/u});
  await user.click(mark);
  const inspector = await screen.findByRole('complementary', {name: 'Session inspector'});
  const noteInput = within(inspector).getByLabelText<HTMLTextAreaElement>('Note');
  const statusSelect = within(inspector).getByLabelText<HTMLSelectElement>('Status');
  await user.type(noteInput, 'Inspector draft survives a failed save');
  await user.click(within(inspector).getByRole('button', {name: 'Save note'}));

  const alert = await within(inspector).findByRole('alert');
  expect(alert.textContent).toBe('Could not save task annotation.');
  expect(noteInput.value).toBe('Inspector draft survives a failed save');
  expect(noteInput.disabled).toBe(false);
  expect(statusSelect.disabled).toBe(false);
  expect(within(inspector).getByRole<HTMLButtonElement>('button', {name: 'Save note'}).disabled).toBe(false);
  expect(within(inspector).queryByText('Note saved.')).toBeNull();
  expect(calls).toEqual([{taskId: 'task-alpha', note: 'Inspector draft survives a failed save'}]);
});
