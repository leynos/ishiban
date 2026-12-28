/** @file Prove that command previews copy only upstream identities owned by their workspace. */
import {describe, expect, it} from 'bun:test';
import {render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type {Session} from '../src/contracts';
import {createDemoSnapshot} from '../src/demo';
import {commandParents, type CommandParent} from '../src/ui/issue-studio/command-parents';
import {demoCatalogue, demoIssues} from '../src/ui/issue-studio/issue-studio-demo';
import {useComposerMemory} from '../src/ui/issue-studio/composer-memory';
import {IssueComposer} from '../src/ui/issue-studio/issue-composer';
import {installStudioFetchMock, resetStudioAfterEach} from './issue-studio-support';
import {StudioPage} from './studio-page';

resetStudioAfterEach();

const snapshot = createDemoSnapshot();
const scope = {workspaceId: 'ws-1', workspaceSlug: 'leynos'};
/** Build a session as the board publishes it for the original provider. */
function owned(overrides: Partial<Session>): Session {
  const [sample] = snapshot.sessions;
  if (!sample) throw new Error('The demo board needs a session');
  return {
    ...sample,
    source: 'metadata',
    archived: false,
    removed: false,
    repoFullName: 'leynos/ishiban',
    providerInstance: 'lody-default',
    isPrimarySource: true,
    supportedActions: ['open'],
    navigation: {kind: 'lody-web', workspace: 'leynos', externalId: 'shared'},
    ...overrides
  };
}
const original = owned({sessionId: 'shared', title: 'Original'});
const peer = owned({
  sessionId: 'opaque-peer',
  title: 'Peer',
  providerInstance: `source:${'a'.repeat(64)}`,
  isPrimarySource: false
});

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
    const native = (workspace: string) =>
      owned({navigation: {kind: 'lody-native', workspace, externalId: 'native-child'}});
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

/** Read the preview text exactly as the operator would copy it. */
function preview() {
  return screen.getByText(/^lody session create/).textContent;
}
/** Find the control that owns the parent choice. */
function parentSelect() {
  return screen.getByLabelText<HTMLSelectElement>('Parent session');
}

/** Compose the first demo issue against the current parent and Lody catalogues. */
function DemoComposer({parents, catalogue}: {parents: readonly CommandParent[]; catalogue?: typeof demoCatalogue}) {
  const memory = useComposerMemory(true);
  const issues = demoIssues.slice(0, 1);
  return <IssueComposer {...{issues, parents, memory, catalogue}} workspace="ws-1" scope="ws-1" />;
}
/** Render the composer with one parent catalogue. */
function composer(parents: readonly CommandParent[]) {
  return <DemoComposer parents={parents} />;
}
/** Find the controls that a chosen parent takes over. */
function projectSelect() {
  return screen.getByLabelText<HTMLSelectElement>('Project');
}
/** Find the local worktree toggle. */
function worktreeToggle() {
  return screen.getByLabelText<HTMLInputElement>('Local worktree');
}
/** Find the shared branch field. */
function branchField() {
  return screen.getByLabelText<HTMLInputElement>('Branch');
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
  const fetchSpy = installStudioFetchMock({
    snapshot: {...snapshot, ...scope, sessions: [peer, owned({sessionId: 'public', title: 'Original'})]}
  });
  render(<StudioPage isDemo={false} />);
  await screen.findByRole('option', {name: 'Original'});
  expect(screen.queryByRole('option', {name: 'Peer'})).toBeNull();
  await userEvent.setup().selectOptions(parentSelect(), 'public');
  const command = preview();
  expect(command).toContain("--parent 'shared'");
  expect(command).not.toContain('opaque-peer');
  for (const [, init] of fetchSpy.mock.calls) expect([undefined, 'GET']).toContain(init?.method);
});

it('disables project, worktree and branch while a parent is chosen, then restores the earlier choices', async () => {
  const parent: CommandParent = {sessionId: 'public', externalId: 'upstream', title: 'Original'};
  const user = userEvent.setup();
  render(<DemoComposer parents={[parent]} catalogue={demoCatalogue} />);
  await user.selectOptions(projectSelect(), 'paper');
  await user.clear(branchField());
  await user.type(branchField(), 'feature-x');

  await user.selectOptions(parentSelect(), 'public');
  const [project, worktree, branch] = [projectSelect(), worktreeToggle(), branchField()];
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
  const branch = `Branch: ${branchField().value}`;
  expect(prompt.value).toContain(branch);

  await user.selectOptions(parentSelect(), 'public');
  expect(prompt.value).not.toContain('Branch:');
  expect(preview()).not.toContain('Branch:');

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
  await user.clear(branchField());
  if (value) await user.type(branchField(), value);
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
  await user.clear(branchField());
  expect(prompt.value).toBe(draft);
  expect(preview()).not.toContain('--branch');
  expect(screen.getByText(/command specifies no branch/).getAttribute('role')).toBe('status');
});
