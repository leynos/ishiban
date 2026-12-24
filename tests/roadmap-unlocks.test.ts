/** @file Test the portfolio simulation independently of the browser and cache. */
import {expect, it} from 'bun:test';
import fc from 'fast-check';
import {indexRoadmap} from '../src/ui/gist/model';
import {unlocks, type Outlook} from '../src/ui/gist/unlocks';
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

it('counts a diamond once, ignores cycles and requires all gates before claiming readiness', () => {
  const index = local([[], [1, 1], [1], [2, 3], [1, 6], [5], [1, 99]]);
  const impact = unlocks(scope, index, 'Ambitious').scores.get(key(1));
  expect(impact).toEqual({score: 3, immediate: [key(2), key(3)], later: [key(4)], shared: []});
  expect(unlocks(scope, index, 'Ikarean').scores.get(key(1))).toEqual(impact);
});

it('halves credit per independent blocker and carries the discount through joins', () => {
  const index = local([[], [], [], [1, 2, 3], [4], [1, 5]]);
  const result = unlocks(scope, index, 'Ikarean').scores.get(key(1));
  expect(result?.score).toBe(0.75);
  expect(result?.shared).toEqual([4, 5, 6].map((n) => ({id: key(n), credit: 0.25})));
  expect(unlocks(scope, index, 'Ambitious').scores.get(key(1))?.score).toBe(0);
});

it('withholds shared credit when an outside blocker has unknown or circular prerequisites', () => {
  const shared = (edges: number[][]) => unlocks(scope, local(edges), 'Ikarean').scores.get(key(1))?.shared;
  expect(shared([[], [], [1, 2]])).toEqual([{id: key(3), credit: 0.5}]);
  expect(shared([[], [], [2], [1, 3]])).toEqual([{id: key(4), credit: 0.5}]);
  expect(shared([[], [99], [1, 2]])).toEqual([]);
  expect(shared([[], [99], [2], [1, 3]])).toEqual([]);
  expect(shared([[], [2], [1, 2]])).toEqual([]);
  expect(shared([[], [3], [2], [3], [1, 4]])).toEqual([]);
});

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

it('keeps all outlooks ordered and bounded by unique open descendants', () => {
  const requires = fc.array(fc.integer({min: 1, max: 10}), {maxLength: 5});
  const graph = fc.array(requires, {maxLength: 14});
  fc.assert(
    fc.property(graph, (edges) => {
      const index = local([[], ...edges]);
      const score = (outlook: Outlook) => unlocks(scope, index, outlook).scores.get(key(1))?.score ?? -1;
      const direct = edges.filter((row) => row.length > 0 && row.every((n) => n === 1)).length;
      expect(score('Immediate')).toBe(direct);
      const ambitious = score('Ambitious');
      expect(ambitious).toBeGreaterThanOrEqual(direct);
      const weighted = score('Ikarean');
      expect(weighted).toBeGreaterThanOrEqual(ambitious);
      expect(weighted).toBeLessThanOrEqual(edges.length);
    })
  );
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
