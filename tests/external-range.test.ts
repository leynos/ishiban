/** @file Prove how an external range selects the open tasks of an upstream roadmap. */
import {expect, it} from 'bun:test';
import fc from 'fast-check';
import {openRange} from '../src/ui/gist/external';

/** Number generated sections and their tasks in source order. */
function roadmap(sections: readonly (readonly string[])[]) {
  const groups = new Map(
    sections.map((states, i) => [`${i + 1}`, states.map((state, j) => ({number: `${i + 1}.${j + 1}`, state}))])
  );
  const items = [...groups.values()].flat();
  for (const item of items) groups.set(item.number, [item]);
  return {items, groups};
}

/** A task belongs to an anchor that is its own number or its section. */
const belongs = (number: string, to: string) => number === to || number.startsWith(`${to}.`);

const states = fc.array(fc.constantFrom('open', 'done'), {maxLength: 4});
const section = fc.integer({min: 1, max: 6}).map(String);
const task = fc.tuple(section, fc.integer({min: 1, max: 5})).map((parts) => parts.join('.'));
const anchor = fc.oneof(section, task);

it('lists exactly the open tasks between both endpoints, or nothing it cannot verify', () => {
  fc.assert(
    fc.property(fc.array(states, {maxLength: 5}), anchor, anchor, (sections, start, end) => {
      const source = roadmap(sections);
      const places = source.items.map(({number}, place) => ({number, place}));
      const left = places.find(({number}) => belongs(number, start))?.place;
      const right = places.findLast(({number}) => belongs(number, end))?.place;
      const isKnown = left !== undefined && right !== undefined && left <= right;
      const expected = isKnown
        ? source.items.filter((item, place) => place >= left && place <= right && item.state === 'open')
        : undefined;
      expect(openRange(source, start, end)).toEqual(expected);
    }),
    {numRuns: 400}
  );
});
