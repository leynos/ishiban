/** @file Verify the archived filter and the result limit in the session list. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {createDemoSnapshot} from '../src/demo';
import {SessionViewer} from '../src/ui/session-viewer/viewer';

afterEach(cleanup);

const demo = createDemoSnapshot();
const [sample] = demo.sessions;
if (!sample) throw new Error('Expected one sample session');
const base = {...sample};
const RESULT = /^leynos\/listed · .*Listed task/u;

/** Show sessions that differ only in the given facts, without a live observer. */
function openDirectory(patches: readonly {title?: string; archived?: boolean}[]): void {
  const sessions = patches.map((patch, index) => ({
    ...base,
    sessionId: `s${index}`,
    parentSessionId: null,
    repoFullName: 'leynos/listed',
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
