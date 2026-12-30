/** @file Check dependency graph layout and branch matching over generated roadmaps. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render} from '@testing-library/react';
import fc from 'fast-check';
import type {Data} from '../src/ui/gist/format';
import {indexRoadmap, links} from '../src/ui/gist/model';
import {Views} from '../src/ui/gist/views';
import {createBoardSnapshot, firstSession} from './board-fixtures';
import {roadmapWithTasks} from './gist-roadmap-fixtures';

afterEach(cleanup);

const TASKS = 7;
/** Name one task of the generated step. */
const anchorAt = (index: number) => `2.2.${index + 1}`;
// The last two indices name tasks that no roadmap contains.
const requirements = fc.array(fc.uniqueArray(fc.nat({max: TASKS + 1}), {maxLength: 3}), {
  minLength: 1,
  maxLength: TASKS
});

/** Build one roadmap whose requirements may be unknown, reflexive or cyclic. */
function roadmap(edges: readonly (readonly number[])[]): Data {
  return roadmapWithTasks(
    edges.map((required, index) => ({
      number: anchorAt(index),
      title: `Task ${index}`,
      state: 'open',
      requires: required.map((source) => anchorAt(source))
    })),
    '2.2'
  );
}

/** Read each rendered box's position in document order. */
function positions(data: Data) {
  const view = render(
    <Views
      data={data}
      controls={{
        index: indexRoadmap(data, new Map()),
        selected: '',
        jump: () => {},
        expandedSteps: new Map(),
        toggleStep: () => {}
      }}
      mode="Dependency Graph (DAG)"
      choose={() => {}}
      query=""
      filter="all"
    />
  );
  const boxes = view.getAllByRole('link').flatMap((link) => {
    const box = link.querySelector('rect');
    const number = link.getAttribute('href')?.replace('#anchor-', '') ?? '';
    return box ? [{number, x: Number(box.getAttribute('x')), y: Number(box.getAttribute('y'))}] : [];
  });
  view.unmount();
  return boxes;
}

/** Find tasks that no topological order can release, by repeated elimination. */
function unresolved(edges: readonly (readonly number[])[]): Set<number> {
  const waiting = new Set(edges.keys());
  for (let size = -1; size !== waiting.size; ) {
    size = waiting.size;
    for (const task of waiting) {
      if (!(edges[task] ?? []).some((required) => waiting.has(required))) waiting.delete(task);
    }
  }
  return waiting;
}

it('draws every task once, at its own finite position', () => {
  fc.assert(
    fc.property(requirements, (edges) => {
      const boxes = positions(roadmap(edges));
      expect(boxes.map((box) => box.number)).toEqual(edges.map((_, index) => anchorAt(index)));
      expect(boxes.every((box) => Number.isFinite(box.x) && Number.isFinite(box.y))).toBe(true);
      expect(new Set(boxes.map((box) => `${box.x},${box.y}`)).size).toBe(boxes.length);
    }),
    {numRuns: 40}
  );
});

it('places resolvable tasks after their prerequisites and cycles in the first column', () => {
  fc.assert(
    fc.property(requirements, (edges) => {
      const columns = positions(roadmap(edges)).map((box) => box.x);
      const stuck = unresolved(edges);
      const cyclic = columns.filter((_, task) => stuck.has(task));
      expect(cyclic.every((column) => column === Math.min(...columns))).toBe(true);
      const gaps = edges
        .flatMap((required, task) => required.map((source) => ({task, source})))
        .filter(({task, source}) => !stuck.has(task) && source < edges.length)
        .map(({task, source}) => Number(columns[task]) - Number(columns[source]));
      expect(gaps.every((gap) => gap > 0)).toBe(true);
    }),
    {numRuns: 60}
  );
});

it('keeps source order from top to bottom within a column', () => {
  fc.assert(
    fc.property(requirements, (edges) => {
      const rows = new Map<number, number>();
      for (const box of positions(roadmap(edges))) {
        expect(box.y).toBeGreaterThan(rows.get(box.x) ?? 0);
        rows.set(box.x, box.y);
      }
    }),
    {numRuns: 40}
  );
});

const part = fc.integer({min: 0, max: 12});
const anchorParts = fc.array(part, {minLength: 3, maxLength: 5});
const optionalIndex = fc.option(fc.nat({max: 4}));

it('links a branch only to its longest exact anchor', () => {
  fc.assert(
    fc.property(
      fc.uniqueArray(anchorParts, {minLength: 1, maxLength: 5, selector: (parts) => parts.join('.')}),
      optionalIndex,
      fc.array(part, {maxLength: 5}),
      fc.constantFrom('', '-ship', '-ship-2-2-1', 'x'),
      (anchors, chosen, extra, suffix) => {
        // Most branches extend a current anchor, so matches and near misses are common.
        const parts = [...(chosen === null ? [] : (anchors[chosen % anchors.length] ?? [])), ...extra];
        const data = roadmapWithTasks(
          anchors.map((anchor) => ({number: anchor.join('.'), title: 'Task', state: 'open', requires: []}))
        );
        const session = {
          ...firstSession(createBoardSnapshot()),
          title: 'Unnumbered work',
          pullRequests: [],
          branchName: `${parts.join('-')}${suffix}`
        };
        // A letter joined to the last number means that it is not a whole component.
        const whole = suffix === 'x' ? parts.slice(0, -1) : parts;
        const prefixes = anchors.filter(
          (anchor) => anchor.length <= whole.length && anchor.every((value, index) => value === whole[index])
        );
        const longest = prefixes.toSorted((a, b) => b.length - a.length)[0];
        const linked = links([session], data);
        expect([...linked.keys()]).toEqual(longest ? [longest.join('.')] : []);
      }
    ),
    {numRuns: 300}
  );
});
