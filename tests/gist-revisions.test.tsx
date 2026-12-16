/** @file Verify upstream selection, source isolation and open tasks across the two roadmap views. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import {resolve} from '../src/ui/gist/external';
import {indexRoadmap} from '../src/ui/gist/model';
import {binding, matchesFrame} from '../src/ui/gist/revision-rules';
import {Workspace} from '../src/ui/gist/workspace';
import {roadmapDetail, roadmapWithTasks, withExternalRequires} from './gist-roadmap-fixtures';

const original = globalThis.fetch;
afterEach(() => {
  cleanup();
  globalThis.localStorage.clear();
  globalThis.fetch = original;
});
const project = 'OrthoConfig';
const scope = {
  workspace: 'ws',
  repository: 'team/weaver',
  options: ['team/weaver', 'team/ortho-config', 'team/tools'],
  isDemo: false,
  refresh: false
};
const selector = {project, start: '2.1', end: null};
const task = {title: 'Publish', number: '2.1.9', state: 'open' as const, requires: []};

/** Keep the local and foreign task numbers identical to expose accidental local edges. */
function local() {
  return withExternalRequires(roadmapWithTasks([task], '2.1'), () => [selector, {...selector, project: 'Tools'}]);
}

it('resolves sections and ranges by source position without guessing missing endpoints', () => {
  const upstream = indexRoadmap(roadmapWithTasks([task, {...task, number: '2.1.10', state: 'done'}], '2.1'), new Map());
  expect(resolve(selector, upstream).open.map((t) => t.number)).toEqual(['2.1.9']);
  expect(resolve({...selector, start: '2.1.10', end: '2.1.9'}, upstream).state).toBe('unverified');
  expect(resolve({...selector, end: '2.1.11'}, upstream).state).toBe('unverified');
});

it.each([
  ['open', 'done', '2.1.9'],
  ['done', 'open', '2.1.10']
] as const)('includes both range ends when 2.1.9 is %s and 2.1.10 is %s', (first, last, open) => {
  const tasks = [
    {...task, state: first},
    {...task, number: '2.1.10', state: last}
  ];
  const upstream = indexRoadmap(roadmapWithTasks(tasks, '2.1'), new Map());
  const fact = resolve({...selector, start: '2.1.9', end: '2.1.10'}, upstream);
  expect(fact.state).toBe('blocked');
  expect(fact.open.map((t) => t.number)).toEqual([open]);
});

it.each([
  [{}, 'team/ortho-config'],
  [{options: [...scope.options, 'other/orthoconfig']}, ''],
  [{repository: 'team/ortho-config'}, ''],
  [{isDemo: true}, '']
])('binds a project to its one other linked repository, given %o', (change, expected) => {
  expect(binding(project, {...scope, ...change})).toBe(expected);
});

const selection = {workspace: 'ws', repository: 'team/tools', revision: 'main'};
const identity = {workspaceId: 'ws', repository: 'team/tools', revision: 'main', refName: 'main'};

it.each([
  [{}, 'main', true],
  [{workspaceId: 'other'}, 'main', false],
  [{repository: 'team/weaver'}, 'main', false],
  [{revision: 'release'}, 'main', false],
  [{refName: 'v1'}, 'main', false],
  [{revision: 'release', refName: 'v1'}, 'release', true]
])('accepts a frame %o for %s only when it answers that selection', (change, revision, expected) => {
  expect(matchesFrame({...identity, ...change}, {...selection, revision})).toBe(expected);
});

/** Nest open and done details under a done task, between two tasks. */
function detailed() {
  const nested = roadmapDetail('2.1.9.2', 'open', [roadmapDetail('2.1.9.2.1', 'open')]);
  const details = [roadmapDetail('2.1.9.1', 'done'), nested, roadmapDetail('2.1.9.3', 'done')];
  const tasks = [
    {...task, number: '2.1.8'},
    {...task, state: 'done' as const, details},
    {...task, number: '2.1.10', state: 'done' as const}
  ];
  return indexRoadmap(roadmapWithTasks(tasks, '2.1'), new Map());
}

it.each<[string, string | null, string, string[]]>([
  ['2.1.9.1', null, 'met', []],
  ['2.1.9.2', null, 'blocked', ['2.1.9.2']],
  ['2.1.9.1', '2.1.9.3', 'blocked', ['2.1.9.2', '2.1.9.2.1']],
  ['2.1.9.3', '2.1.10', 'met', []],
  ['2.1.8', '2.1.9.1', 'blocked', ['2.1.8']],
  ['2.1.9', '2.1.9.2', 'blocked', ['2.1.9.2']],
  ['2.1.9', '2.1.10', 'met', []],
  ['2.1', null, 'blocked', ['2.1.8']],
  ['2.1.9.3', '2.1.9.1', 'unverified', []],
  ['2.1.9.1', '2.1.9', 'unverified', []],
  ['2.1.9.9', null, 'unverified', []]
])('judges upstream details for %s to %s by source position', (start, end, state, open) => {
  const fact = resolve({project, start, end}, detailed());
  expect<string>(fact.state).toBe(state);
  expect(fact.open.map((t) => t.number)).toEqual(open);
});

it('keeps upstream details out of progress totals', () => {
  expect(detailed().overall).toEqual({done: 2, total: 3, percent: 67});
});

it.each(['open', 'done'] as const)('leaves local progress alone when the upstream task is %s', (state) => {
  const upstream = indexRoadmap(roadmapWithTasks([{...task, state}], '2.1'), new Map());
  const external = new Map([
    [project, upstream],
    ['Tools', upstream]
  ]);
  const index = indexRoadmap(local(), new Map(), external);
  expect(index.overall).toEqual({done: 0, total: 1, percent: 0});
  expect(index.complete(task.number)).toBe(false);
});

/** Respond with a different completion state on the release. */
function showRoadmap(change: Record<string, string> = {}, refresh = false) {
  const read = mock(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'http://localhost');
    const repository = url.searchParams.get('repo');
    const revision = url.searchParams.get('revision');
    const done = revision === 'release' || repository === 'team/tools';
    const data = roadmapWithTasks([{...task, title: 'Upstream work', state: done ? 'done' : 'open'}], '2.1');
    return Response.json({
      workspaceId: 'ws',
      repository,
      revision,
      refName: revision === 'release' ? 'v1' : 'main',
      commitOid: 'a'.repeat(40),
      path: 'docs/roadmap.md',
      export: data,
      ...change
    });
  });
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  render(
    <Workspace
      data={local()}
      scope={{...scope, refresh}}
      source={null}
      sessions={new Map()}
      path="docs/roadmap.md"
      memory={{selected: task.number, drafts: new Map(), scroll: 0}}
      renderDraft={() => null}
    />
  );
  return read;
}

it('shares the selected tag between graph and ledger and leaves the second repository alone', async () => {
  const read = showRoadmap();
  await screen.findByText('Upstream work');
  fireEvent.click(screen.getByText('Dependency Graph (DAG)'));
  expect(screen.getByRole('link', {name: /Publish, blocked.*Upstream work/})).toBeTruthy();
  fireEvent.change(screen.getByLabelText('OrthoConfig revision'), {target: {value: 'release'}});
  await screen.findByRole('link', {name: /Publish, ready/});
  expect(screen.getByText(/team\/ortho-config · v1/)).toBeTruthy();
  fireEvent.click(screen.getByText('Structured Ledger'));
  expect(screen.getByLabelText<HTMLSelectElement>('OrthoConfig revision').value).toBe('release');
  expect(screen.getByLabelText<HTMLSelectElement>('Tools revision').value).toBe('main');
  expect(read).toHaveBeenCalledTimes(3);
});

it.each([
  [false, null],
  [true, '1']
])('asks each project for %p as its forced refresh', async (refresh, expected) => {
  const read = showRoadmap({}, refresh);
  await screen.findByText('Upstream work');
  const sent = read.mock.calls.map(([input]) => new URL(String(input), 'http://localhost').searchParams);
  expect(sent.map((query) => query.get('repo'))).toEqual(['team/ortho-config', 'team/tools']);
  expect(sent.map((query) => query.get('refresh'))).toEqual([expected, expected]);
});

it.each<[string, Record<string, string>]>([
  ['another workspace', {workspaceId: 'other'}],
  ['a branch other than main for main', {refName: 'feature'}],
  ['another revision', {revision: 'release'}],
  ['a malformed commit', {commitOid: 'abc123'}]
])('treats a response for %s as unavailable', async (_reason, change) => {
  showRoadmap(change);
  expect(await screen.findAllByText('Roadmap unavailable')).toHaveLength(2);
  expect(screen.getAllByText('OrthoConfig 2.1 · unverified')).toHaveLength(2);
  fireEvent.click(screen.getByText('Dependency Graph (DAG)'));
  const box = screen.getByRole('link', {name: /Publish, unverified/}).querySelector('rect');
  expect(box?.getAttribute('fill')).toBe('#eee7f5');
});

it('restores the chosen dependency revision before issuing the first read', async () => {
  showRoadmap();
  fireEvent.change(screen.getByLabelText('OrthoConfig revision'), {target: {value: 'release'}});
  await screen.findByText(/team\/ortho-config · v1/);
  cleanup();
  const read = showRoadmap();
  await screen.findByText(/team\/ortho-config · v1/);
  expect(screen.getByLabelText<HTMLSelectElement>('Tools revision').value).toBe('main');
  expect(read).toHaveBeenCalledTimes(2);
});
