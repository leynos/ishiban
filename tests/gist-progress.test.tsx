/** @file Verify independent repository progress reads and authoritative totals. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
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
function Host({
  options = ['org/current', 'org/next', 'org/foreign'],
  isDemo = false
}: {
  options?: string[];
  isDemo?: boolean;
}) {
  return usePicker(
    {
      workspace: 'w',
      repository: 'org/current',
      options,
      setChoice: () => {},
      isDemo
    },
    data
  );
}
/** Answer every roadmap read for the requested repository in workspace `w`. */
function echoReads() {
  return mock((input: RequestInfo | URL) => {
    const repository = new URL(String(input), 'http://localhost').searchParams.get('repo');
    return Promise.resolve(roadmapResponse(repository));
  });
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
it('checks other projects on load while rejecting a foreign workspace', async () => {
  const read = mock((input: RequestInfo | URL) => {
    const repository = new URL(String(input), 'http://localhost').searchParams.get('repo');
    return Promise.resolve(roadmapResponse(repository, repository === 'org/foreign' ? 'elsewhere' : 'w'));
  });
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  render(<Host />);
  expect(await screen.findByRole('option', {name: 'org/next · 3/7 · 43%'})).toBeTruthy();
  expect(await screen.findByRole('option', {name: 'org/foreign · Unavailable'})).toBeTruthy();
  expect(read).toHaveBeenCalledTimes(2);
  expect(screen.queryByText(/Checking \d+ of/)).toBeNull();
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

it('stops the background scan when the page closes', async () => {
  let finish: ((response: Response) => void) | undefined;
  const read = mock(
    (_input: RequestInfo | URL, _init?: RequestInit) =>
      new Promise<Response>((resolve) => {
        finish = resolve;
      })
  );
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  const view = render(<Host />);
  expect(await screen.findByText('Checking 1 of 2 repositories')).toBeTruthy();
  const signal = read.mock.calls[0]?.[1]?.signal;
  expect(signal?.aborted).toBe(false);
  view.unmount();
  expect(signal?.aborted).toBe(true);
  finish?.(roadmapResponse('org/next'));
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(read).toHaveBeenCalledTimes(1);
});

it('checks every linked repository with one read in flight', async () => {
  const options = ['org/current', ...Array.from({length: 12}, (_, index) => `org/repo-${index}`)];
  let inFlight = 0;
  let peak = 0;
  const echo = echoReads();
  const read = mock(async (input: RequestInfo | URL) => {
    inFlight += 1;
    peak = Math.max(peak, inFlight);
    await new Promise((resolve) => setTimeout(resolve, 1));
    inFlight -= 1;
    return echo(input);
  });
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  render(<Host options={options} />);
  expect(await screen.findByRole('option', {name: 'org/repo-11 · 3/7 · 43%'})).toBeTruthy();
  expect(read).toHaveBeenCalledTimes(12);
  expect(peak).toBe(1);
  expect(screen.queryByText(/Checking \d+ of/)).toBeNull();
});

it('reads no repositories in demo mode', async () => {
  const read = echoReads();
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  render(<Host isDemo />);
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(read).not.toHaveBeenCalled();
  expect(screen.queryByText(/Checking \d+ of/)).toBeNull();
  const labels = screen.getAllByRole('option', {hidden: true}).map((option) => option.textContent);
  expect(labels.filter((label) => label.includes('%'))).toEqual([]);
});
