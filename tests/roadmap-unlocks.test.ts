/** @file Test how roadmap evidence becomes the tasks that the unlock policy scores. */
import {expect, it} from 'bun:test';
import {indexRoadmap} from '../src/ui/gist/model';
import {unlocks} from '../src/ui/gist/unlocks';
import {roadmapDetail, roadmapWithTasks} from './gist-roadmap-fixtures';

const repository = 'team/ortho-config';
/** Qualify a local number so consumers can reuse the same anchor. */
const key = (n: number) => `${repository}/2.0.${n}`;
const scope = {repository, options: [repository, 'team/weaver']};

/** Each position gives the prerequisites of a numbered open task, starting at one. */
function local(edges: number[][]) {
  const data = roadmapWithTasks(
    edges.map((parents, i) => ({
      number: `2.0.${i + 1}`,
      title: `Task ${i + 1}`,
      state: 'open',
      requires: parents.map((n) => `2.0.${n}`)
    }))
  );
  return indexRoadmap(data, new Map());
}

it('joins cross-project ranges and overlapping selectors without guessing ambiguous names', () => {
  const index = local([[], [1]]);
  const project = 'OrthoConfig';
  const range = {project, start: '2.0.1', end: '2.0.2'};
  const prefix = {project, start: '2.0.1', end: null};
  const tasks = [[prefix], [prefix, range], [{...prefix, project: 'Missing'}, prefix]].map((external_requires, i) => ({
    number: `2.0.${i + 1}`,
    state: 'open' as const,
    requires: [],
    external_requires
  }));
  const portfolio = new Map([['team/weaver', {tasks, groups: {}}]]);
  const result = unlocks({...scope, portfolio}, index, 'Ambitious');
  expect(result.coverage).toBe(2);
  expect(result.scores.get(key(1))?.immediate.toSorted()).toEqual([key(2), 'team/weaver/2.0.1']);
  expect(result.scores.get(key(1))?.later).toEqual(['team/weaver/2.0.2']);
  const ambiguous = {...scope, portfolio, options: [...scope.options, 'other/ortho_config']};
  expect(unlocks(ambiguous, index, 'Ikarean').scores.get(key(1))?.score).toBe(1);
});

it('respects selected release evidence and never credits a HEAD change against an immutable tag', () => {
  const requirement = {project: 'OrthoConfig', start: '2.0.1', end: null};
  const consumer = {
    number: '1.1.1',
    title: 'Ship',
    state: 'open' as const,
    requires: [],
    external_requires: [requirement]
  };
  const data = roadmapWithTasks([consumer]);
  const index = indexRoadmap(data, new Map(), new Map([['OrthoConfig', local([[]])]]));
  const upstream = {number: '2.0.1', state: 'open' as const, requires: [], external_requires: []};
  const portfolio = new Map([[repository, {tasks: [upstream], groups: {}}]]);
  const selected = {...scope, repository: 'team/weaver', portfolio};
  expect(unlocks(selected, index).scores.get(key(1))?.score).toBe(1);
  expect(unlocks(selected, index, 'Ikarean', [repository]).scores.get(key(1))?.score).toBe(0);
  const unresolved = indexRoadmap(data, new Map());
  expect(unlocks(selected, unresolved, 'Ikarean').scores.get(key(1))?.score).toBe(0);
});

it('drops requirements that the displayed export has met and leaves its inputs unchanged', () => {
  const task = {number: '2.0.1', requires: [], external_requires: []};
  const met = roadmapWithTasks([
    {number: '2.0.1', title: 'Done', state: 'done', requires: []},
    {number: '2.0.2', title: 'Next', state: 'open', requires: ['2.0.1']},
    {number: '2.0.3', title: 'Last', state: 'open', requires: ['2.0.2']}
  ]);
  const index = indexRoadmap(met, new Map());
  // The cached copy is older than the displayed export, so it must not be scored.
  const portfolio = new Map([[repository, {tasks: [{...task, state: 'open' as const}], groups: {}}]]);
  const {tasks, nodes, groups, children, sessions} = index;
  const inputs = {
    met,
    tasks,
    nodes,
    groups,
    children,
    sessions,
    scope: {...scope, portfolio},
    releases: ['team/weaver']
  };
  const before = structuredClone(inputs);
  const result = unlocks(inputs.scope, index, 'Ikarean', inputs.releases);
  expect([...result.scores.keys()]).toEqual([key(2)]);
  expect(result.scores.get(key(2))?.immediate).toEqual([key(3)]);
  expect(result.coverage).toBe(1);
  expect(inputs).toEqual(before);
});

/** An open parent task whose one detail has its own checkbox. */
const parent = (state: 'open' | 'done') => ({
  number: '2.0.1',
  title: 'Parent',
  state: 'open' as const,
  requires: [],
  details: [roadmapDetail('2.0.1.1', state)]
});

it('treats a checked detail of an open task as met', () => {
  const consumer = {number: '2.0.2', title: 'Consumer', state: 'open' as const, requires: ['2.0.1.1']};
  const canStart = (state: 'open' | 'done') => {
    const index = indexRoadmap(roadmapWithTasks([parent(state), consumer]), new Map());
    return unlocks(scope, index).scores.has(key(2));
  };
  expect(canStart('done')).toBe(true);
  expect(canStart('open')).toBe(false);
});

it('earns nothing upstream while a consumer waits for one open detail', () => {
  const upstream = indexRoadmap(roadmapWithTasks([parent('open')]), new Map());
  const task = {number: '2.0.1', state: 'open' as const, requires: [], external_requires: []};
  const portfolio = new Map([[repository, {tasks: [task], groups: {}}]]);
  const score = (start: string) => {
    const external_requires = [{project: 'OrthoConfig', start, end: null}];
    const data = roadmapWithTasks([{number: '1.1.1', title: 'Ship', state: 'open', requires: [], external_requires}]);
    const index = indexRoadmap(data, new Map(), new Map([['OrthoConfig', upstream]]));
    return unlocks({...scope, repository: 'team/weaver', portfolio}, index, 'Ikarean').scores.get(key(1))?.score;
  };
  expect(score('2.0.1')).toBe(1);
  // Checking the task does not check its detail, so the consumer may still wait.
  expect(score('2.0.1.1')).toBe(0);
});

/** Build one numbered phase for the group expansion parity fixture. */
const groupPhase = (number: string, count: number, requires: string[]) =>
  roadmapWithTasks(
    Array.from({length: count}, (_, i) => ({
      number: `${number}.${i + 1}`,
      title: 'Task',
      state: 'open' as const,
      requires
    })),
    number
  );

it('ranks 65 group selectors expanding to 8,320 edges identically to roadmap_portfolio', () => {
  const parents = groupPhase('2.0', 128, []);
  const consumers = groupPhase('2.1', 65, ['2.0']);
  const phases = parents.phases.map((phase) => ({
    ...phase,
    steps: [...phase.steps, ...consumers.phases.flatMap((item) => item.steps)]
  }));
  const index = indexRoadmap({...parents, phases}, new Map());
  const result = unlocks({repository: 'acme/app', options: ['acme/app']}, index, 'Ikarean');
  const expected = {
    immediate: [],
    later: [],
    shared: Array.from({length: 65}, (_, i) => ({id: `acme/app/2.1.${i + 1}`, credit: 0.5 ** 127})),
    score: 65 * 0.5 ** 127
  };
  expect(result.scores).toEqual(new Map(Array.from({length: 128}, (_, i) => [`acme/app/2.0.${i + 1}`, expected])));
  expect(result.leaders).toEqual([1, 10, 100, 101, 102].map((i) => [`acme/app/2.0.${i}`, expected]));
});
