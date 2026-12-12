/** @file Verify independent repository progress reads and authoritative totals. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Schema} from 'effect';
import examples from '../src/ui/gist/examples.json';
import {ExportSchema, indexRoadmap} from '../src/ui/gist/model';
import {usePicker} from '../src/ui/gist/sources';

const original = globalThis.fetch;
const data = Schema.decodeUnknownSync(ExportSchema)(examples['leynos/netsuke'].data);
afterEach(() => {
  cleanup();
  globalThis.fetch = original;
});
/** Present one current roadmap and two unread repositories. */
function Host() {
  return usePicker(
    {
      workspace: 'w',
      repository: 'org/current',
      options: ['org/current', 'org/next', 'org/foreign'],
      setChoice: () => {},
      isDemo: false
    },
    data
  );
}
it('checks other projects on request while rejecting a foreign workspace', async () => {
  const user = userEvent.setup();
  const read = mock((input: RequestInfo | URL) => {
    const repository = new URL(String(input), 'http://localhost').searchParams.get('repo');
    return Promise.resolve(
      Response.json({
        repository,
        workspaceId: repository === 'org/foreign' ? 'elsewhere' : 'w',
        path: 'docs/roadmap.md',
        oid: 'a',
        markdown: '',
        export: data,
        freshness: 'cached'
      })
    );
  });
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  render(<Host />);
  expect(read).not.toHaveBeenCalled();
  await user.click(screen.getByText(/Repository progress/));
  await user.click(screen.getByText('Check next 2 repositories'));
  expect(await screen.findByRole('option', {name: 'org/next · 3/7 · 43%'})).toBeTruthy();
  expect(await screen.findByRole('option', {name: 'org/foreign · Unavailable'})).toBeTruthy();
  expect(read).toHaveBeenCalledTimes(2);
});
it('rolls up steps without counting details and leaves the source unchanged', () => {
  const simulated = indexRoadmap(data, new Set(['6.1.2']), new Map());
  expect(simulated.counts('6.1')).toEqual({done: 2, total: 2, percent: 100});
  expect(simulated.counts('6')).toEqual({done: 2, total: 4, percent: 50});
  expect(simulated.overall.done).toBe(4);
  expect(indexRoadmap(data, new Set(), new Map()).overall.done).toBe(3);
});
