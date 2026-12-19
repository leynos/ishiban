/** @file Verify task annotations, draft ownership, and board editing controls. */
import {afterEach, expect, it} from 'bun:test';
import {fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {createDemoSnapshot} from '../src/demo';
import type {TaskAnnotation} from '../src/contracts';
import {Board} from '../src/ui/board';
import {firstSession, followingSnapshot} from './board-fixtures';
import {
  cleanupAnnotationView,
  annotationControlFallback,
  fixtureAnnotations,
  installAnnotationFetchMock
} from './task-annotation-fetch-fixture';
import {annotationSnapshot, familyAnnotationSnapshot} from './task-annotation-fields';

afterEach(cleanupAnnotationView);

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
      return annotationControlFallback(url, init?.method);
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

const parentNote: TaskAnnotation = {status: 'blocked', note: 'Parent saved', updatedAt: '2026-12-09T20:11:00Z'};
const childNote: TaskAnnotation = {status: 'prioritized', note: 'Child saved', updatedAt: '2026-12-09T20:12:00Z'};

/** Locate the primary editor without mistaking a secondary member's note for it. */
function primaryEditor(inspector: HTMLElement): HTMLElement {
  const heading = within(inspector).getByRole('heading', {name: 'Task status & note'});
  const section = heading.closest('section');
  if (!section) throw new Error('The primary annotation editor is missing');
  return section;
}

/** Show the joined family including its optional sibling. */
async function joinedInspector(annotations: Record<string, TaskAnnotation>) {
  installAnnotationFetchMock();
  render(<Board connection="Connected" snapshot={familyAnnotationSnapshot(annotations, true)} />);
  return openParentEditor('inspector');
}

it('exposes both former-root annotations in the inspector after their families merge', async () => {
  const inspector = await joinedInspector({
    child: {...childNote, note: 'Child blocker', status: 'blocked'},
    sibling: {...parentNote, note: 'Sibling follow-up', status: 'prioritized'}
  });
  expect(within(inspector).getByDisplayValue('Child blocker')).toBeTruthy();
  expect(within(inspector).getByDisplayValue('Sibling follow-up')).toBeTruthy();
});

it('omits an unannotated sibling from inspector editors', async () => {
  const inspector = await joinedInspector({parent: parentNote, child: childNote});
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
