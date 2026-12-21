/** @file Exercise owner selection with overlapping upstream identities. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import fc from 'fast-check';
import {groupSessions} from '../src/session-families';
import {supportsAgentDetails} from '../src/source-health';
import {filterSessions} from '../src/ui/board-model';
import {Board} from '../src/ui/board';
import {createBoardSnapshot, firstSession, followingSnapshot} from './board-fixtures';

afterEach(cleanup);

it('keeps the offline owner selectable separately from an equal upstream ID', async () => {
  const user = userEvent.setup();
  const alias = `source:${'a'.repeat(64)}`;
  const session = {
    ...firstSession(createBoardSnapshot()),
    source: 'persisted' as const,
    archived: false,
    supportedActions: ['open'] as const,
    navigation: {kind: 'lody-web' as const, workspace: 'team', externalId: 'shared'}
  };
  const base = followingSnapshot([
    {...session, sessionId: 'shared', title: 'Hosted work', providerInstance: 'lody-default'},
    {...session, sessionId: 'public-local', title: 'Local work', providerInstance: alias, supportedActions: []}
  ]);
  const local = {
    ...base.collector,
    providerInstance: alias,
    state: 'disconnected' as const,
    connectivity: 'offline' as const,
    sourceFreshness: 'stale' as const
  };
  const snapshot = {...base, collector: {...base.collector, sources: [local]}};
  render(<Board snapshot={snapshot} connection="Connected" />);
  const filter = screen.getByRole('combobox', {name: 'Provider'});
  await user.selectOptions(filter, alias);
  expect(screen.queryByRole('button', {name: /Hosted work/u})).toBeNull();
  await user.click(screen.getByRole('button', {name: /Local work/u}));
  expect(screen.getByRole('complementary', {name: 'Session inspector'}).textContent).toContain(`Source · ${alias}`);
  expect(screen.getByText('Session destination unavailable.')).toBeTruthy();
  expect(screen.getByText('Agent details unsupported.')).toBeTruthy();
  await user.selectOptions(filter, 'lody-default');
  expect(screen.getByRole('button', {name: /Hosted work/u})).toBeTruthy();
});

it('keeps unnamed legacy rows separate from a named provider', async () => {
  const user = userEvent.setup();
  const session = {...firstSession(createBoardSnapshot()), archived: false};
  const snapshot = followingSnapshot([
    {...session, sessionId: 'old', title: 'Earlier session', providerInstance: undefined},
    {...session, sessionId: 'new', title: 'Named session', providerInstance: 'lody-default'}
  ]);
  render(<Board snapshot={snapshot} connection="Connected" />);
  await user.selectOptions(screen.getByRole('combobox', {name: 'Provider'}), 'Unspecified');
  expect(screen.getByRole('button', {name: /Earlier session/u})).toBeTruthy();
  expect(screen.queryByRole('button', {name: /Named session/u})).toBeNull();
});

it('retains a selected owner after its last session disappears', async () => {
  const user = userEvent.setup();
  const base = {...firstSession(createBoardSnapshot()), archived: false};
  const other = {...base, sessionId: 'other', providerInstance: 'other', title: 'Remaining work'};
  const selected = {...base, providerInstance: 'selected', title: 'Selected work'};
  const {rerender} = render(<Board snapshot={followingSnapshot([selected, other])} connection="Connected" />);
  const filter = screen.getByRole('combobox', {name: 'Provider'});
  await user.selectOptions(filter, 'selected');
  expect(screen.getByRole('button', {name: /Selected work/u})).toBeTruthy();
  rerender(<Board snapshot={followingSnapshot([other])} connection="Connected" />);
  expect(screen.getByRole('option', {name: 'selected', selected: true})).toBeTruthy();
  expect(screen.getByText('No sessions match these filters.')).toBeTruthy();
  expect(screen.queryByRole('button', {name: /Remaining work/u})).toBeNull();
});

it('checks explicit agent permission before looking up a named provider', () => {
  const named = {providerInstance: 'peer'};
  expect(supportsAgentDetails({...named, supportedActions: ['open', 'agent']})).toBe(true);
  expect(supportsAgentDetails({...named, supportedActions: ['open']})).toBe(false);
  expect(supportsAgentDetails(named)).toBe(false);
  expect(supportsAgentDetails({})).toBe(true);
  expect(supportsAgentDetails({supportedActions: []})).toBe(false);
});

it('omits the provider filter for multiple sessions from one owner', () => {
  const sessions = createBoardSnapshot().sessions.map((session) => ({...session, providerInstance: 'lody-default'}));
  render(<Board snapshot={followingSnapshot(sessions)} connection="Connected" />);
  expect(screen.queryByRole('combobox', {name: 'Provider'})).toBeNull();
});

it('retains exactly the selected provider’s family members, including unnamed legacy sessions', () => {
  const base = firstSession(createBoardSnapshot());
  const owners = [undefined, 'lody-default', `source:${'b'.repeat(64)}`] as const;
  const extraOwners = fc.array(fc.constantFrom(...owners), {maxLength: 20});
  fc.assert(
    fc.property(extraOwners, (others) => {
      const sessions = [...owners, ...others].flatMap((providerInstance, index) => {
        const rootId = `family-${index}`;
        const root = {
          ...base,
          providerInstance,
          sessionId: rootId,
          parentSessionId: null,
          source: 'persisted' as const
        };
        return [root, {...root, sessionId: `child-${index}`, parentSessionId: rootId}];
      });
      const families = groupSessions(sessions, new Map());
      for (const owner of owners) {
        const provider = owner ?? 'Unspecified';
        const filtered = filterSessions(families, {query: '', activityFilter: 'all', includeArchived: true, provider});
        const actual = filtered.flatMap(({members}) => members.map(({sessionId}) => sessionId));
        const expected = sessions.flatMap((session) => (session.providerInstance === owner ? [session.sessionId] : []));
        expect(actual.toSorted()).toEqual(expected.toSorted());
      }
    })
  );
});
