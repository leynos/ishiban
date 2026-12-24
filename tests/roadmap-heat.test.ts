/** @file Test the shared labels and colours of the unlock overlay. */
import {expect, it} from 'bun:test';
import {mark, scale, type Heatmap} from '../src/ui/gist/use-heatmap';

/** Give one task a score without building a roadmap. */
function overlay(score: number): Heatmap {
  const scores = new Map([['team/a/1.1.1', {score, immediate: ['x'], later: [], shared: []}]]);
  const result = {scores, leaders: [], coverage: 1, repository: 'team/a', outlook: 'Ikarean' as const};
  return {enabled: true, toggle: () => {}, outlook: 'Ikarean', choose: () => {}, result};
}

it.each([
  [5, '5+', '5'],
  [4.99, '2+', '4.99'],
  [2, '2+', '2'],
  [1, '1+', '1'],
  [0.5, '>0', '0.5'],
  [0.001, '>0', '<0.01']
])('marks a score of %p with the %s band', (score, band, value) => {
  const heat = mark(overlay(score), '1.1.1');
  expect(heat?.fill).toBe(scale.find(({label}) => label === band)?.fill ?? 'missing');
  expect(heat?.value).toBe(value);
  expect(heat?.label).toBe(`Unlock potential ${value} · 1 immediate · 0 later`);
});

it('leaves a task unmarked without a positive score or an active overlay', () => {
  expect(mark(overlay(0), '1.1.1')).toBeUndefined();
  expect(mark(overlay(1), '1.1.2')).toBeUndefined();
  expect(mark(undefined, '1.1.1')).toBeUndefined();
});
