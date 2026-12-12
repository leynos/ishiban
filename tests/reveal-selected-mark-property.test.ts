/** @file Check reveal geometry over reachable board scrollports and task marks. */
import {expect, it} from 'bun:test';
import fc from 'fast-check';
import {computeRevealScrollLeft, type RevealScrollGeometry} from '../src/ui/reveal-selected-mark';

interface GeometrySeed {
  readonly clientWidth: number;
  readonly stickyWidth: number;
  readonly scrollExtra: number;
  readonly markWidth: number;
  readonly scrollSeed: number;
  readonly markSeed: number;
}

const geometrySeed: fc.Arbitrary<GeometrySeed> = fc.record({
  clientWidth: fc.integer({min: 320, max: 800}),
  stickyWidth: fc.integer({min: 120, max: 192}),
  scrollExtra: fc.integer({min: 0, max: 1800}),
  markWidth: fc.integer({min: 8, max: 120}),
  scrollSeed: fc.integer({min: 0, max: 5000}),
  markSeed: fc.integer({min: 0, max: 5000})
});

/** Derive rectangles from one reachable content position and scroll offset. */
function reachableGeometry(seed: GeometrySeed): RevealScrollGeometry {
  const scrollWidth = seed.clientWidth + seed.scrollExtra;
  const scrollLeft = seed.scrollSeed % (seed.scrollExtra + 1);
  const availablePositions = scrollWidth - seed.stickyWidth - seed.markWidth + 1;
  const contentLeft = seed.stickyWidth + (seed.markSeed % availablePositions);
  const markLeft = contentLeft - scrollLeft;
  return {
    scrollLeft,
    scrollWidth,
    clientWidth: seed.clientWidth,
    containerLeft: 0,
    containerRight: seed.clientWidth,
    stickyRight: seed.stickyWidth,
    markLeft,
    markRight: markLeft + seed.markWidth
  };
}

it('reveals a reachable mark within bounds and settles after one movement', () => {
  fc.assert(
    fc.property(geometrySeed, (seed) => {
      const geometry = reachableGeometry(seed);
      const target = computeRevealScrollLeft(geometry);
      const maxScrollLeft = geometry.scrollWidth - geometry.clientWidth;
      if (target === null) {
        expect(
          maxScrollLeft === 0 ||
            (geometry.markLeft >= geometry.stickyRight && geometry.markRight <= geometry.containerRight)
        ).toBe(true);
        return;
      }
      expect(target).toBeGreaterThanOrEqual(0);
      expect(target).toBeLessThanOrEqual(maxScrollLeft);
      const shift = geometry.scrollLeft - target;
      const settled = {
        ...geometry,
        scrollLeft: target,
        markLeft: geometry.markLeft + shift,
        markRight: geometry.markRight + shift
      };
      expect(settled.markLeft).toBeGreaterThanOrEqual(settled.stickyRight);
      expect(settled.markRight).toBeLessThanOrEqual(settled.containerRight);
      expect(computeRevealScrollLeft(settled)).toBeNull();
    }),
    {numRuns: 250}
  );
});
