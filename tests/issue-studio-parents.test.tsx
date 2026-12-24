/** @file Prove that command previews copy only upstream identities owned by their workspace. */
import {describe, expect, it} from 'bun:test';
import {render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type {Session} from '../src/contracts';
import {createDemoSnapshot} from '../src/demo';
import {commandParents, type CommandParent} from '../src/ui/issue-studio/command-parents';
import {demoIssues} from '../src/ui/issue-studio/issue-studio-demo';
import {useComposerMemory} from '../src/ui/issue-studio/composer-memory';
import {IssueComposer} from '../src/ui/issue-studio/issue-composer';
import {IssueStudio} from '../src/ui/issue-studio/issue-studio';
import {installStudioFetchMock, resetStudioAfterEach} from './issue-studio-support';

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
    'a blank identity': {navigation: {kind: 'lody-web', workspace: 'leynos', externalId: ' '}}
  } satisfies Record<string, Partial<Session>>;
  for (const [name, overrides] of Object.entries(unproven)) {
    it(`omits ${name}`, () => expect(commandParents([owned(overrides)], scope)).toEqual([]));
  }
});

/** Read the preview text exactly as the operator would copy it. */
function preview() {
  return screen.getByText(/^lody session create/).textContent;
}
/** Find the control that owns the parent choice. */
function parentSelect() {
  return screen.getByLabelText<HTMLSelectElement>('Parent session');
}

/** Compose the first demo issue against the current parent catalogue. */
function DemoComposer({parents}: {parents: readonly CommandParent[]}) {
  const memory = useComposerMemory(true);
  const issues = demoIssues.slice(0, 1);
  return <IssueComposer {...{issues, parents, memory}} workspace="ws-1" scope="ws-1" catalogue={undefined} />;
}
/** Render the composer with one parent catalogue. */
function composer(parents: readonly CommandParent[]) {
  return <DemoComposer parents={parents} />;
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
  render(<IssueStudio isDemo={false} workspaceSlug="leynos" />);
  await screen.findByRole('option', {name: 'Original'});
  expect(screen.queryByRole('option', {name: 'Peer'})).toBeNull();
  await userEvent.setup().selectOptions(parentSelect(), 'public');
  const command = preview();
  expect(command).toContain("--parent 'shared'");
  expect(command).not.toContain('opaque-peer');
  for (const [, init] of fetchSpy.mock.calls) expect([undefined, 'GET']).toContain(init?.method);
});
