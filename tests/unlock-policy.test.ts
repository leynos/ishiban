/** @file Test the unlock scores on plain dependency facts. */
import {expect, it} from 'bun:test';
import fc from 'fast-check';
import {outlooks, rankUnlocks, type Impact, type Outlook} from '../src/unlock-policy';

/** Each position gives the prerequisites of a numbered open task, starting at one. */
const work = (edges: readonly (readonly number[])[], unverified: readonly number[] = []) =>
  edges.map((parents, i) => ({
    id: `${i + 1}`,
    waiting: new Set(parents.map(String)),
    isUnverified: unverified.includes(i + 1)
  }));
/** Read the impact of completing the first task. */
const first = (edges: readonly (readonly number[])[], outlook: Outlook, unverified?: readonly number[]) =>
  rankUnlocks(work(edges, unverified), outlook).scores.get('1');

it('counts a diamond once, ignores cycles and requires all gates before claiming readiness', () => {
  const edges = [[], [1], [1], [2, 3], [1, 6], [5], [1, 99]];
  const impact = first(edges, 'Ambitious');
  expect(impact).toEqual({score: 3, immediate: ['2', '3'], later: ['4'], shared: []});
  expect(first(edges, 'Ikarean')).toEqual(impact);
});

it('halves credit per independent blocker and carries the discount through joins', () => {
  const edges = [[], [], [], [1, 2, 3], [4], [1, 5]];
  const result = first(edges, 'Ikarean');
  expect(result?.score).toBe(0.75);
  expect(result?.shared).toEqual(['4', '5', '6'].map((id) => ({id, credit: 0.25})));
  expect(first(edges, 'Ambitious')?.score).toBe(0);
});

it.each([
  ['an independent blocker', [[], [], [1, 2]], [], ['3']],
  ['a blocker with known requirements', [[], [], [2], [1, 3]], [], ['4']],
  ['a blocker that waits for an unlisted task', [[], [99], [1, 2]], [], []],
  ['a blocker behind unverified evidence', [[], [], [2], [1, 3]], [2], []],
  ['a blocker that requires itself', [[], [2], [1, 2]], [], []],
  ['a blocker behind a cycle', [[], [3], [2], [3], [1, 4]], [], []]
])('credits shared work only behind blockers that can clear: %s', (_, edges, unverified, credited) => {
  expect(first(edges, 'Ikarean', unverified)?.shared).toEqual(credited.map((id) => ({id, credit: 0.5})));
});

it('shortlists the five highest positive scores and breaks ties by name', () => {
  // Tasks 1 to 7 are candidates. Task 7 releases nothing and task 6 releases two tasks.
  const edges = [[], [], [], [], [], [], [], [6], [6], [5], [4], [3], [2], [1]];
  const {leaders, scores} = rankUnlocks(work(edges), 'Immediate');
  expect(leaders.map(([id, {score}]) => [id, score])).toEqual([
    ['6', 2],
    ['1', 1],
    ['2', 1],
    ['3', 1],
    ['4', 1]
  ]);
  expect(scores.get('7')?.score).toBe(0);
  expect(rankUnlocks(work([[], []]), 'Ikarean').leaders).toEqual([]);
});

const requires = fc.uniqueArray(fc.integer({min: 1, max: 10}), {maxLength: 5});
const graphs = fc.array(requires, {maxLength: 14});

it('keeps all outlooks ordered and bounded by unique open descendants', () => {
  fc.assert(
    fc.property(graphs, (edges) => {
      const [immediate, ambitious, weighted] = outlooks.map((outlook) => first([[], ...edges], outlook)?.score ?? -1);
      expect(immediate).toBe(edges.filter((row) => row.length > 0 && row.every((n) => n === 1)).length);
      expect(ambitious).toBeGreaterThanOrEqual(immediate ?? 0);
      expect(weighted).toBeGreaterThanOrEqual(ambitious ?? 0);
      expect(weighted).toBeLessThanOrEqual(edges.length);
    })
  );
});

/** Grow a set of task numbers until every admissible one has joined. */
function closure(size: number, admits: (n: number, members: ReadonlySet<number>) => boolean) {
  const numbers = Array.from({length: size}, (_, i) => i + 1);
  let members = new Set<number>();
  for (const _ of numbers) members = new Set(numbers.filter((n) => admits(n, members)));
  return members;
}

it('credits exactly the descendants that could finish if every open task were worked through', () => {
  const barriers = fc.uniqueArray(fc.integer({min: 2, max: 15}), {maxLength: 3});
  fc.assert(
    fc.property(graphs, barriers, (rows, unverified) => {
      const edges = [[], ...rows];
      const parents = (n: number): readonly number[] => edges[n - 1] ?? [];
      const finished = closure(
        edges.length,
        (n, done) => !unverified.includes(n) && parents(n).every((p) => done.has(p))
      );
      const reached = closure(edges.length, (n, seen) => n === 1 || parents(n).some((p) => seen.has(p)));
      const impact = first(edges, 'Ikarean', unverified);
      const shared = impact?.shared.map(({id}) => id) ?? [];
      const credited = new Set([...(impact?.immediate ?? []), ...(impact?.later ?? []), ...shared]);
      reached.delete(1);
      expect(credited).toEqual(new Set([...reached].flatMap((n) => (finished.has(n) ? [`${n}`] : []))));
    })
  );
});

const missing: Impact = {immediate: [], later: [], shared: [], score: -1};

/** State the credit rule for tasks whose prerequisites all have lower numbers. */
function expectedCredits(edges: readonly (readonly number[])[]) {
  const credits = new Map([[1, 1]]);
  for (const [i, parents] of edges.entries()) {
    const incoming = parents.flatMap((n) => credits.get(n) ?? []);
    if (incoming.length > 0) credits.set(i + 1, Math.min(...incoming) / 2 ** (parents.length - incoming.length));
  }
  credits.delete(1);
  return [...credits];
}

it('gives each task the lowest credit that reaches it, halved for every outside blocker', () => {
  fc.assert(
    fc.property(graphs, (rows) => {
      // Without cycles, every task can finish, so none is left out.
      const edges = [[], ...rows].map((parents, i) => parents.filter((n) => n <= i));
      const {immediate, later, shared, score} = first(edges, 'Ikarean') ?? missing;
      const whole = [...immediate, ...later].map((id) => ({id, credit: 1}));
      const actual = [...whole, ...shared].map(({id, credit}): [number, number] => [Number(id), credit]);
      const expected = expectedCredits(edges);
      // Comparing lists rather than maps also proves that no task is counted twice.
      expect(actual.toSorted(([a], [b]) => a - b)).toEqual(expected);
      expect(score).toBe(expected.reduce((sum, [, credit]) => sum + credit, 0));
    })
  );
});

it.each([
  {names: ['bar', 'Zoo', 'cat', 'Foo', 'Alpha', 'bee'], expected: ['Alpha', 'Foo', 'Zoo', 'bar', 'bee']},
  {names: ['\u{10000}', '\uE000'], expected: ['\uE000', '\u{10000}']}
])('breaks equal scores by Unicode code point before taking five leaders from $names', ({names, expected}) => {
  const tasks = names.flatMap((name) => {
    const id = `acme/${name}/1.1.1`;
    return [
      {id, waiting: new Set<string>(), isUnverified: false},
      {id: `acme/${name}/1.1.2`, waiting: new Set([id]), isUnverified: false}
    ];
  });
  const {leaders} = rankUnlocks(tasks, 'Immediate');
  expect(leaders.map(([id, {score}]) => [id, score])).toEqual(expected.map((name) => [`acme/${name}/1.1.1`, 1]));
});
