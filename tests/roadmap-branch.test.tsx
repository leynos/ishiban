/** @file Keep the branch named by a roadmap prompt and by its command the same. */
import {afterEach, expect, it, mock} from 'bun:test';
import {act, cleanup, render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {parentSelect, preview} from './command-parent-support';
import {emptyBank, scope, task} from './roadmap-draft-support';
import type {CommandParent} from '../src/ui/issue-studio/command-parents';
import {Draft, type SavedDraft} from '../src/ui/issue-studio/roadmap-draft';

const originalFetch = globalThis.fetch;
const bank = {...emptyBank, templates: {Implement: 'Template'}, builtins: ['Implement'], template: 'Implement'};

afterEach(() => {
  cleanup();
  globalThis.fetch = originalFetch;
});

/** Render each preview on the requested branch, or on a suggestion when none is given. */
function mount(drafts = new Map<string, SavedDraft>(), isDemo = false, commandParents: CommandParent[] = []) {
  const read = mock(async (_url: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method !== 'POST') return Response.json(bank);
    const branch = JSON.parse(String(init.body)).branch || 'suggested';
    return Response.json({...scope, prompt: `Work on ${branch}.`, branch});
  });
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  const context = {repository: scope.repository, workspace: 'ws', isDemo, catalogue: undefined, commandParents};
  render(<Draft context={context} task={task} path="docs/roadmap.md" suggestions={[]} drafts={drafts} />);
  return {drafts, read, user: userEvent.setup()};
}
/** Find the prompt once its preview has arrived. */
function prompt() {
  return screen.findByLabelText<HTMLTextAreaElement>('Roadmap prompt');
}
/** Read the prompt once its preview has arrived. */
async function promptText() {
  const field = await prompt();
  return field.value;
}
/** Replace the branch as an operator would. */
async function chooseBranch(user: ReturnType<typeof userEvent.setup>, value: string) {
  const field = screen.getByLabelText('Branch');
  await user.clear(field);
  if (value) await user.type(field, value);
}
/** Replace the whole prompt as an operator would. */
async function rewrite(user: ReturnType<typeof userEvent.setup>, text: string) {
  const field = await prompt();
  await user.clear(field);
  await user.type(field, text);
}
/** Return the visible mismatch notice, if any. */
function notice() {
  return screen.queryByText(/The prompt was written for branch/)?.textContent;
}

it('renders the prompt again for a typed branch', async () => {
  const {user} = mount();
  await prompt();
  await chooseBranch(user, 'mine');
  await waitFor(async () => expect(await promptText()).toBe('Work on mine.'));
  const command = preview();
  expect(command).toContain("--branch 'mine'");
  expect(command).toContain('Work on mine.');
  expect(notice()).toBeUndefined();
});

it.each([
  ['before', false],
  ['after', true]
])('ignores a first suggestion that arrives %s the typed branch is rendered', async (_order, isLast) => {
  const {read, user} = mount();
  const suggestion = Promise.withResolvers<Response>();
  const respond = read.getMockImplementation();
  // Hold only the preview that names no branch, so typing always comes first.
  read.mockImplementation((url, init) => {
    const isFirst = init?.method === 'POST' && !JSON.parse(String(init.body)).branch;
    return isFirst ? suggestion.promise : (respond?.(url, init) ?? Promise.reject(new Error('No preview.')));
  });
  await waitFor(() => expect(read.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(true));
  await chooseBranch(user, 'early');
  const field = screen.getByLabelText<HTMLInputElement>('Branch');
  expect(field.value).toBe('early');
  if (isLast) await prompt();
  await act(async () => {
    suggestion.resolve(Response.json({...scope, prompt: 'Work on suggested.', branch: 'suggested'}));
    await Bun.sleep(0);
  });
  expect(field.value).toBe('early');
  expect(screen.queryAllByDisplayValue('Work on suggested.').length).toBe(0);
  await waitFor(async () => expect(await promptText()).toBe('Work on early.'));
  expect(field.value).toBe('early');
  expect(preview()).toContain("--branch 'early'");
});

it('warns when an edited prompt still names the previous branch', async () => {
  const {user} = mount();
  await user.type(await prompt(), ' Edited');
  await chooseBranch(user, 'mine');
  expect(notice()).toContain('branch suggested. The command uses mine.');
  expect(await promptText()).toBe('Work on suggested. Edited');
  await user.type(await prompt(), ' Now on mine');
  expect(notice()).toContain('branch suggested. The command uses mine.');
  await rewrite(user, 'Work on mine.');
  expect(notice()).toBeUndefined();
});

it.each([
  ['suggest', 'Work on suggested.'],
  ['mine', 'Work on mine-too.'],
  ['mine', 'Work on mine/two.'],
  ['mine', 'Work on team/mine.'],
  ['mine', 'Work on mine.2.'],
  ['v1.2', 'Work on v1x2.'],
  ['mine', 'Work on mine+next.'],
  ['mine', 'Work on mine@next.'],
  ['mine', 'Work on next+mine.'],
  ['mine', 'Work on mine(two).'],
  ['mine', 'Work on mine!two.'],
  ['mine', 'Work on (one)mine.']
])('does not take a longer or similar name for the branch %s in "%s"', async (branch, text) => {
  const {user} = mount();
  await rewrite(user, text);
  await chooseBranch(user, branch);
  expect(notice()).toContain(`The command uses ${branch}.`);
});

it.each([
  'Work on `feature/c++(1).x`.',
  'Work on feature/c++(1).x',
  'Use "feature/c++(1).x", then stop.'
])('accepts a corrected branch with punctuation in %s', async (text) => {
  const {user} = mount();
  await rewrite(user, text);
  await chooseBranch(user, 'feature/c++(1).x');
  expect(notice()).toBeUndefined();
});

it.each([
  'Work on mine!',
  'Work on the branch (mine), then stop.',
  "Use mine's worktree."
])('accepts a short branch beside ordinary punctuation in %s', async (text) => {
  const {user} = mount();
  await rewrite(user, text);
  await chooseBranch(user, 'mine');
  expect(notice()).toBeUndefined();
});

it('clears the warning when the template is restored on the typed branch', async () => {
  const {user} = mount();
  await user.type(await prompt(), ' Edited');
  await chooseBranch(user, 'mine');
  await prompt();
  await user.click(screen.getByRole('button', {name: 'Reset template'}));
  await waitFor(async () => expect(await promptText()).toBe('Work on mine.'));
  expect(notice()).toBeUndefined();
});

it('warns when the command sets no branch', async () => {
  const {user} = mount();
  await prompt();
  await chooseBranch(user, '');
  await prompt();
  expect(notice()).toContain('The command sets no branch.');
  expect(preview()).not.toContain('--branch');
});

it('restores a typed branch and an edited prompt after a remount', async () => {
  const {drafts, user} = mount();
  await user.type(await prompt(), ' Edited');
  await chooseBranch(user, 'mine');
  cleanup();
  mount(drafts);
  expect(await promptText()).toBe('Work on suggested. Edited');
  expect(screen.getByLabelText<HTMLInputElement>('Branch').value).toBe('mine');
  expect(notice()).toContain('The command uses mine.');
});

it('keeps an edited prompt visible, editable and copyable after a failed preview', async () => {
  const {drafts, read, user} = mount();
  await user.type(await prompt(), ' Edited');
  read.mockImplementation(async () => Response.json({description: 'Preview refused.'}, {status: 400}));
  await chooseBranch(user, 'mine');
  await screen.findByText('Preview refused.');
  expect(await promptText()).toBe('Work on suggested. Edited');
  expect(screen.getByRole('button', {name: 'Copy prompt'})).toBeTruthy();
  await user.type(await prompt(), ' again');
  expect(drafts.get(task.anchor)?.prompt).toEqual({text: 'Work on suggested. Edited again', branch: 'suggested'});
  await user.click(screen.getByRole('button', {name: 'Reset template'}));
  expect(drafts.get(task.anchor)?.prompt).toBeNull();
});

it('accepts a typed Demo branch without a request or a warning', async () => {
  const {read, user} = mount(undefined, true);
  await chooseBranch(user, 'mine');
  expect(preview()).toContain("--branch 'mine'");
  expect(notice()).toBeUndefined();
  expect(read).not.toHaveBeenCalled();
});

it('warns while a child session prompt names a branch, until the operator removes it', async () => {
  const {user} = mount(undefined, false, [{sessionId: 'public', externalId: 'upstream', title: 'Original'}]);
  await prompt();
  expect(screen.queryByText(/uses its parent's branch/)).toBeNull();
  await user.selectOptions(parentSelect(), 'public');
  expect(screen.getByText(/uses its parent's branch/).textContent).toContain('names branch suggested.');
  expect(preview()).not.toContain('--branch');

  await rewrite(user, 'Work on the task.');
  expect(screen.queryByText(/uses its parent's branch/)).toBeNull();
  await user.selectOptions(parentSelect(), '');
  expect(preview()).toContain("--branch 'suggested'");
});
