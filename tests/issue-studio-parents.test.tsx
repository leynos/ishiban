/** @file Prove that command previews copy only upstream identities owned by their workspace. */
import {describe, expect, it} from 'bun:test';
import {render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type {Session} from '../src/contracts';
import {commandParents, matchingSessions, type CommandParent} from '../src/ui/issue-studio/command-parents';
import {demoCatalogue, demoIssues} from '../src/ui/issue-studio/issue-studio-demo';
import {useComposerMemory} from '../src/ui/issue-studio/composer-memory';
import {IssueComposer} from '../src/ui/issue-studio/issue-composer';
import {installStudioFetchMock, resetStudioAfterEach} from './issue-studio-support';
import {
  boardWith,
  expectOriginalParent,
  original,
  owned,
  parentSelect,
  peer,
  preview,
  scope
} from './command-parent-support';
import {StudioPage} from './studio-page';

resetStudioAfterEach();

/** Publish a native child for one upstream workspace. */
function native(workspace: string) {
  return owned({navigation: {kind: 'lody-native', workspace, externalId: 'native-child'}});
}

describe('commandParents', () => {
  it('separates two providers sharing a repository and external ID', () => {
    expect(commandParents([peer, original], scope)).toEqual([
      {sessionId: 'shared', externalId: 'shared', title: 'Original'}
    ]);
  });

  it('copies the upstream ID when the public ID differs', () => {
    const [parent] = commandParents([owned({sessionId: 'public'})], scope);
    expect(parent).toMatchObject({sessionId: 'public', externalId: 'shared'});
  });

  it('accepts a native route only for the command workspace', () => {
    expect(commandParents([native('ws-1')], {workspaceId: 'ws-1'})).toHaveLength(1);
    expect(commandParents([native('leynos')], scope)).toEqual([]);
  });

  it('keeps projections that predate provider ownership', () => {
    const {providerInstance: _p, isPrimarySource: _s, supportedActions: _a, navigation: _n, ...legacy} = original;
    expect(commandParents([{...legacy, sessionId: 'legacy'}], {workspaceId: 'ws-1'})).toEqual([
      {sessionId: 'legacy', externalId: 'legacy', title: 'Original'}
    ]);
    expect(commandParents([{...legacy, isPrimarySource: false}], scope)).toEqual([]);
  });

  const unproven = {
    'an unrelated upstream workspace': {
      navigation: {kind: 'lody-web', workspace: 'elsewhere', externalId: 'shared'}
    },
    'a session without a published identity': {navigation: null},
    'an unbound session': {providerInstance: 'unbound:', isPrimarySource: false, navigation: null},
    'a conflicting owner claim': {isPrimarySource: false},
    'an option-like identity': {navigation: {kind: 'lody-web', workspace: 'leynos', externalId: '--help'}},
    'a blank identity': {navigation: {kind: 'lody-web', workspace: 'leynos', externalId: ' '}},
    'a child session, because Lody rejects nested children': {parentSessionId: 'public'}
  } satisfies Record<string, Partial<Session>>;
  for (const [name, overrides] of Object.entries(unproven)) {
    it(`omits ${name}`, () => expect(commandParents([owned(overrides)], scope)).toEqual([]));
  }

  it('keeps a session whose parent link is null', () => {
    expect(commandParents([owned({parentSessionId: null})], scope)).toHaveLength(1);
  });
});

/** Compose the first demo issue against the current parent and Lody catalogues. */
function DemoComposer({parents, catalogue}: {parents: readonly CommandParent[]; catalogue?: typeof demoCatalogue}) {
  const memory = useComposerMemory(true);
  const issues = demoIssues.slice(0, 1);
  return (
    <IssueComposer
      {...{issues, parents, memory, catalogue}}
      workspace="ws-1"
      scope="ws-1"
      openPrs={[]}
      arePrsCurrent={true}
      arePrsTruncated={false}
      refreshPrs={() => null}
    />
  );
}
/** Render the composer with one parent catalogue. */
function composer(parents: readonly CommandParent[]) {
  return <DemoComposer parents={parents} />;
}
/** Find the controls that a chosen parent takes over. */
function workContext() {
  return {
    project: screen.getByLabelText<HTMLSelectElement>('Project'),
    worktree: screen.getByLabelText<HTMLInputElement>('Local worktree'),
    branch: screen.getByLabelText<HTMLInputElement>('Branch')
  };
}

it('forgets a parent that leaves the catalogue until it is chosen again', async () => {
  const parent: CommandParent = {sessionId: 'public', externalId: 'upstream', title: 'Original'};
  const view = render(composer([parent]));
  await userEvent.setup().selectOptions(parentSelect(), 'public');
  const chosen = preview();
  expect(chosen).toContain("--parent 'upstream'");
  expect(chosen).not.toContain('public');

  view.rerender(composer([]));
  expect(preview()).not.toContain('--parent');
  view.rerender(composer([parent]));
  expect(preview()).not.toContain('--parent');
  expect(parentSelect().value).toBe('');
});

it('offers only proven parents from the live snapshot and never runs the command', async () => {
  const active = owned({sessionId: 'public', title: 'Original'});
  const snapshot = boardWith([
    peer,
    active,
    owned({sessionId: 'archived', title: 'Archived', archived: true}),
    owned({sessionId: 'removed', title: 'Removed', removed: true})
  ]);
  expect(matchingSessions(snapshot, 'leynos/ishiban')).toEqual([peer, active]);
  const fetchSpy = installStudioFetchMock({snapshot});
  render(<StudioPage isDemo={false} />);
  await expectOriginalParent();
  expect([...parentSelect().options].map(({value}) => value)).toEqual(['', 'public']);
  for (const [, init] of fetchSpy.mock.calls) expect([undefined, 'GET']).toContain(init?.method);
});

it('disables project, worktree and branch while a parent is chosen, then restores the earlier choices', async () => {
  const parent: CommandParent = {sessionId: 'public', externalId: 'upstream', title: 'Original'};
  const user = userEvent.setup();
  render(<DemoComposer parents={[parent]} catalogue={demoCatalogue} />);
  await user.selectOptions(workContext().project, 'paper');
  await user.clear(workContext().branch);
  await user.type(workContext().branch, 'feature-x');

  await user.selectOptions(parentSelect(), 'public');
  const {project, worktree, branch} = workContext();
  const note = screen.getByText("A child session reuses its parent's project and branch.");
  expect([project.disabled, worktree.disabled, branch.disabled]).toEqual([true, true, true]);
  for (const control of [project, worktree, branch]) {
    expect(control.getAttribute('aria-describedby')).toContain(note.id);
  }
  const chosen = preview();
  expect(chosen).not.toContain('--local-project');
  expect(chosen).not.toContain('--branch');
  expect(chosen).toContain("--parent 'upstream'");

  await user.selectOptions(parentSelect(), '');
  expect(screen.queryByText("A child session reuses its parent's project and branch.")).toBeNull();
  expect([project.disabled, worktree.disabled, branch.disabled]).toEqual([false, false, false]);
  expect(project.value).toBe('paper');
  expect(branch.value).toBe('feature-x');
  const restored = preview();
  expect(restored).toContain("--local-project 'paper'");
  expect(restored).toContain("--branch 'feature-x'");
});

it('copies no branch for a child session, in the prompt or the command', async () => {
  const parent: CommandParent = {sessionId: 'public', externalId: 'upstream', title: 'Original'};
  const user = userEvent.setup();
  render(composer([parent]));
  const prompt = screen.getByLabelText<HTMLTextAreaElement>('Composed prompt');
  const branch = `Work branch: ${workContext().branch.value}`;
  expect(prompt.value).toContain(branch);

  await user.selectOptions(parentSelect(), 'public');
  expect(prompt.value).not.toContain('Work branch:');
  expect(preview()).not.toContain('Work branch:');

  await user.selectOptions(parentSelect(), '');
  expect(prompt.value).toContain(branch);
});

it('warns when a manual draft names a branch that a child session will not use', async () => {
  const parent: CommandParent = {sessionId: 'public', externalId: 'upstream', title: 'Original'};
  const user = userEvent.setup();
  render(composer([parent]));
  await user.type(screen.getByLabelText('Composed prompt'), ' More.');
  expect(screen.queryByText(/uses its parent's branch/)).toBeNull();
  await user.selectOptions(parentSelect(), 'public');
  expect(screen.getByText(/uses its parent's branch/).getAttribute('role')).toBe('status');
});

it.each(['', '   '])('omits a cleared branch %j from both generated outputs', async (value) => {
  const user = userEvent.setup();
  render(composer([]));
  await user.clear(workContext().branch);
  if (value) await user.type(workContext().branch, value);
  const command = preview();
  expect(command).not.toContain('--branch');
  expect(command).not.toContain('Branch:');
});

it('keeps a manual branch instruction and warns when the command branch is cleared', async () => {
  const user = userEvent.setup();
  render(composer([]));
  const prompt = screen.getByLabelText<HTMLTextAreaElement>('Composed prompt');
  await user.type(prompt, ' More.');
  const draft = prompt.value;
  await user.clear(workContext().branch);
  expect(prompt.value).toBe(draft);
  expect(preview()).not.toContain('--branch');
  expect(screen.getByText(/command specifies no branch/).getAttribute('role')).toBe('status');
});
