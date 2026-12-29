/** @file Check the pure unlock label and score band used by roadmap views. */
import {expect, it} from 'bun:test';
import {mark, scale} from '../src/ui/gist/heatmap-presentation';

it('labels an immediate score and selects its matching band', () => {
  const result = {
    scores: new Map([['team/a/1.1.1', {score: 2.5, immediate: ['team/a/1.1.2'], later: [], shared: []}]]),
    leaders: [],
    coverage: 1,
    repository: 'team/a',
    outlook: 'Immediate' as const
  };
  expect(mark({result}, '1.1.1')).toEqual({
    fill: scale.find(({label}) => label === '2+')?.fill,
    value: '2.5',
    label: 'Unlock potential 2.5 · 1 immediate · 0 later'
  });
});
