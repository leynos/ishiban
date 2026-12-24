/** @file Verify the search, archived filter and result limit in the session list. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type {Session} from '../src/contracts';
import {createDemoSnapshot} from '../src/demo';
import {SessionViewer} from '../src/ui/session-viewer/viewer';

afterEach(cleanup);

const demo = createDemoSnapshot();
const [sample] = demo.sessions;
if (!sample) throw new Error('Expected one sample session');
const base = {...sample};
const RESULT = /^leynos\/listed · .*Listed task/u;

/** Show sessions that differ only in the given facts, without a live observer. */
function openDirectory(patches: readonly Partial<Session>[]): void {
  const sessions = patches.map((patch, index) => ({
    ...base,
    sessionId: `s${index}`,
    parentSessionId: null,
    repoFullName: 'leynos/listed',
    branchName: 'main',
    title: `Listed task ${index}`,
    archived: false,
    ...patch
  }));
  render(<SessionViewer demo={{...demo, sessions}} />);
}

it('hides archived sessions until the operator includes them', async () => {
  openDirectory([{}, {title: 'Listed task archived', archived: true}]);
  const names = () => screen.getAllByRole('button', {name: RESULT}).map((row) => row.textContent);
  const current = names();
  expect(current).toEqual([expect.stringContaining('Listed task 0')]);
  await userEvent.selectOptions(screen.getByRole('combobox', {name: 'Show'}), 'Include archived');
  expect(names().toSorted()).toEqual([
    expect.stringContaining('Listed task 0'),
    expect.stringContaining('Listed task archived')
  ]);
});

it.each([
  [200, 200],
  [201, 200]
])('lists %d matching sessions as %d rows', (count, rows) => {
  openDirectory(Array.from({length: count}, () => ({})));
  expect(screen.getAllByRole('button', {name: RESULT})).toHaveLength(rows);
  expect(screen.getByText(`${count} matching sessions`)).toBeTruthy();
  expect(screen.queryAllByText(/^Showing 200 results/u)).toHaveLength(count > rows ? 1 : 0);
});

it.each([
  ['PEER/OTHER', ['By repository']],
  ['fix-login', ['By branch']],
  ['Session-Zed', ['By ID']],
  ['no such session', []]
])('finds sessions by %s', async (query, titles) => {
  openDirectory([
    {title: 'By repository', repoFullName: 'peer/other'},
    {title: 'By branch', branchName: 'fix-login'},
    {title: 'By ID', sessionId: 'session-zed'}
  ]);
  const list = screen.getByRole('searchbox', {name: 'Find session'}).closest('section');
  if (!list) throw new Error('Expected the session list');
  await userEvent.type(screen.getByPlaceholderText('Repository, branch or title'), query);
  expect(within(list).queryAllByRole('button', {name: /By /u})).toHaveLength(titles.length);
  for (const title of titles) expect(within(list).getByRole('button', {name: new RegExp(title, 'u')})).toBeTruthy();
  const count = titles.length === 1 ? '1 matching session' : `${titles.length} matching sessions`;
  expect(within(list).getByText(count)).toBeTruthy();
});
