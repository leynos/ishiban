/** @file Verify independent repository progress reads and authoritative totals. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import fc from 'fast-check';
import {Schema} from 'effect';
import examples from '../src/ui/gist/examples.json';
import {ExportSchema, indexRoadmap} from '../src/ui/gist/model';
import {usePicker} from '../src/ui/gist/sources';
import {roadmapWithTasks} from './gist-roadmap-fixtures';

const original = globalThis.fetch;
const data = Schema.decodeUnknownSync(ExportSchema)(examples['leynos/netsuke'].data);
afterEach(() => {
  cleanup();
  globalThis.fetch = original;
});
/** Present one current roadmap and two unread repositories. */
function Host({options = ['org/current', 'org/next', 'org/foreign']}: {options?: string[]}) {
  return usePicker(
    {
      workspace: 'w',
      repository: 'org/current',
      options,
      setChoice: () => {},
      isDemo: false
    },
    data
  );
}
/** Build a valid source frame for repository progress tests. */
function roadmapResponse(repository: string | null, workspace = 'w') {
  return Response.json({
    repository,
    workspaceId: workspace,
    path: 'roadmap.md',
    oid: 'a',
    markdown: '',
    export: data,
    freshness: 'refreshed'
  });
}
it('checks other projects on request while rejecting a foreign workspace', async () => {
  const user = userEvent.setup();
  const read = mock((input: RequestInfo | URL) => {
    const repository = new URL(String(input), 'http://localhost').searchParams.get('repo');
    return Promise.resolve(roadmapResponse(repository, repository === 'org/foreign' ? 'elsewhere' : 'w'));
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
  const index = indexRoadmap(data, new Map());
  expect(index.counts('6.1')).toEqual({done: 1, total: 2, percent: 50});
  expect(index.counts('6')).toEqual({done: 1, total: 4, percent: 25});
  expect(index.overall).toEqual({done: 3, total: 7, percent: 43});
});

it('indexes generated version 2 tasks in source order with exact progress totals', () => {
  const taskStates = fc.array(fc.boolean(), {minLength: 1, maxLength: 30});
  fc.assert(
    fc.property(taskStates, (states) => {
      const tasks = states.map((done, index) => ({
        number: `2.0.${index + 1}`,
        title: `Task ${index + 1}`,
        state: done ? ('done' as const) : ('open' as const),
        requires: index === 0 ? [] : ['2.0.1', '2.0.1']
      }));
      const source = roadmapWithTasks(tasks);
      const index = indexRoadmap(source, new Map());
      const done = states.filter(Boolean).length;
      const expected = {done, total: states.length, percent: Math.round((done / states.length) * 100)};
      expect(index.tasks.map(({number}) => number)).toEqual(tasks.map(({number}) => number));
      expect(index.overall).toEqual(expected);
      expect(index.counts('2')).toEqual(expected);
      expect(index.counts('2.0')).toEqual(expected);
      expect(index.nodes.size).toBe(states.length + 2);
      expect(source.phases[0]?.steps[0]?.tasks).toHaveLength(states.length);
    }),
    {numRuns: 40}
  );
});

it('stops a pending repository scan before checking the next item', async () => {
  const user = userEvent.setup();
  let finish: ((response: Response) => void) | undefined;
  const read = mock(
    () =>
      new Promise<Response>((resolve) => {
        finish = resolve;
      })
  );
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  render(<Host />);
  await user.click(screen.getByText(/Repository progress/));
  await user.click(screen.getByText('Check next 2 repositories'));
  expect(await screen.findByText('Stop checking · 2 left')).toBeTruthy();
  await user.click(screen.getByText('Stop checking · 2 left'));
  finish?.(roadmapResponse('org/next'));
  expect(await screen.findByText('Check next 2 repositories')).toBeTruthy();
  expect(read).toHaveBeenCalledTimes(1);
});

it('checks at most ten repositories per explicit batch', async () => {
  const user = userEvent.setup();
  const options = ['org/current', ...Array.from({length: 12}, (_, index) => `org/repo-${index}`)];
  const read = mock((input: RequestInfo | URL) => {
    const repository = new URL(String(input), 'http://localhost').searchParams.get('repo');
    return Promise.resolve(roadmapResponse(repository));
  });
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  render(<Host options={options} />);
  await user.click(screen.getByText(/Repository progress/));
  await user.click(screen.getByText('Check next 10 repositories'));
  await waitFor(() => expect(read).toHaveBeenCalledTimes(10));
  expect(await screen.findByText('Check next 2 repositories')).toBeTruthy();
  expect(read).toHaveBeenCalledTimes(10);
});
