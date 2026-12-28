/** @file Check section visibility independently of the ledger and browser. */
import {expect, it} from 'bun:test';
import type {Phase} from '../src/ui/gist/format';
import {filters, indexRoadmap} from '../src/ui/gist/model';
import {isPhaseShown, visibleSteps} from '../src/ui/gist/search-text';
import {roadmapWithTasks} from './gist-roadmap-fixtures';

const data = roadmapWithTasks([{number: '2.1.1', title: 'Ship', state: 'open', requires: []}], '2.1');
const [phase] = data.phases;
const [step] = phase?.steps ?? [];
if (!phase || !step) throw new Error('Expected the fixture to contain one step');
const note = {key: null, value: 'Deferred work', entries: []};
const alone: Phase = {...phase, steps: [], trailing: [note]};
const notes = {...step, number: '2.2', tasks: [], entries: [note]};
const mixed: Phase = {...phase, steps: [step, notes]};
const index = indexRoadmap({...data, phases: [mixed]}, new Map());

it('shows a phase containing only a matching trailing note', () => {
  expect(isPhaseShown(alone, [], {query: 'deferred', filter: 'all'})).toBe(true);
  expect(isPhaseShown(alone, [], {query: 'absent', filter: 'all'})).toBe(false);
});

it('keeps the mixed phase when only the taskless step matches', () => {
  const search = {query: 'deferred', filter: 'all'} as const;
  const steps = visibleSteps(mixed, index, search);
  expect(steps).toEqual([{step: notes, tasks: []}]);
  expect(isPhaseShown(mixed, steps, search)).toBe(true);
});

it.each(filters.filter((filter) => filter !== 'all'))('hides sections without tasks for %s', (filter) => {
  const search = {query: '', filter};
  expect(visibleSteps(mixed, index, search).map(({step}) => step.number)).not.toContain('2.2');
  expect(isPhaseShown(alone, [], search)).toBe(false);
});

it('preserves source order and tasks for an empty query', () => {
  expect(visibleSteps(mixed, index, {query: '', filter: 'all'})).toEqual([
    {step, tasks: step.tasks},
    {step: notes, tasks: []}
  ]);
});
