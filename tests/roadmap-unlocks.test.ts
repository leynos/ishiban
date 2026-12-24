/** @file Test how roadmap evidence becomes the tasks that the unlock policy scores. */
import {expect, it} from 'bun:test';
import {indexRoadmap} from '../src/ui/gist/model';
import {unlocks} from '../src/ui/gist/unlocks';
import {roadmapWithTasks} from './gist-roadmap-fixtures';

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

it('treats a checked detail of an open task as met', () => {
  const data = roadmapWithTasks([
    {number: '2.0.1', title: 'Parent', state: 'open', requires: []},
    {number: '2.0.2', title: 'Consumer', state: 'open', requires: ['2.0.1.1']}
  ]);
  const consumer = (state: 'open' | 'done') => {
    const detail = {number: '2.0.1.1', title: 'Detail', state, requires: [], entries: [], details: []};
    const phases = data.phases.map((phase) => ({
      ...phase,
      steps: phase.steps.map((step) => ({
        ...step,
        tasks: step.tasks.map((task) => (task.number === '2.0.1' ? {...task, details: [detail]} : task))
      }))
    }));
    return unlocks(scope, indexRoadmap({...data, phases}, new Map())).scores.has(key(2));
  };
  expect(consumer('done')).toBe(true);
  expect(consumer('open')).toBe(false);
});
