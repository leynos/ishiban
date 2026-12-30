/** @file Check how the inspector and the ledger show prerequisites in other projects. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, render, screen, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {useState} from 'react';
import {Inspector} from '../src/ui/gist/inspector';
import {Ledger} from '../src/ui/gist/ledger';
import type {Step} from '../src/ui/gist/format';
import {indexRoadmap} from '../src/ui/gist/model';
import {roadmapWithTasks, withExternalRequires} from './gist-roadmap-fixtures';

afterEach(cleanup);

const task = {title: 'Publish', number: '2.1.9', state: 'open' as const, requires: []};
const upstream = [
  {...task, title: 'Ship the parser', number: '3.1.1'},
  {...task, title: 'Write the notes', number: '3.1.2'}
];
const data = withExternalRequires(roadmapWithTasks([task], '2.1'), () => [{project: 'Tools', start: '3.1', end: null}]);

/** Index the local task against an upstream roadmap, or against none. */
function controls(states?: readonly ('open' | 'done')[]) {
  const tasks = upstream.map((item, i) => ({...item, state: states?.[i] ?? item.state}));
  const external = new Map(states && [['Tools', indexRoadmap(roadmapWithTasks(tasks, '3.1'), new Map())]]);
  return {
    index: indexRoadmap(data, new Map(), external),
    selected: task.number,
    jump: mock((_anchor: string) => {}),
    expandedSteps: new Map<string, boolean>(),
    toggleStep: mock((_step: Step) => {})
  };
}

it.each<[string, readonly ('open' | 'done')[] | undefined, string, string[]]>([
  ['an open upstream', ['open', 'open'], 'blocked', ['3.1.1 Ship the parser', '3.1.2 Write the notes']],
  ['a partly open upstream', ['done', 'open'], 'blocked', ['3.1.2 Write the notes']],
  ['a finished upstream', ['done', 'done'], 'met', []],
  ['a missing upstream', undefined, 'unverified', []]
])('lists in the inspector what remains for %s', (_name, states, state, open) => {
  render(<Inspector controls={controls(states)} path="docs/roadmap.md" />);
  const section = screen.getByRole('heading', {name: `Tools 3.1 · ${state}`}).parentElement;
  if (!section) throw new Error('The heading must sit in its section');
  expect(
    within(section)
      .queryAllByRole('listitem')
      .map((item) => item.textContent)
  ).toEqual(open);
});

/** Keep the selection as the page does, so that a click has a visible result. */
function Selectable({given}: {given: ReturnType<typeof controls>}) {
  const [selected, jump] = useState('');
  const live = {...given, selected, jump};
  return (
    <>
      <Ledger data={data} controls={live} filters={{query: '', filter: 'all'}} />
      <Inspector controls={live} path="docs/roadmap.md" />
    </>
  );
}

it.each<[readonly ('open' | 'done')[] | undefined, string]>([
  [['open', 'open'], '2 open'],
  [['done', 'open'], '1 open'],
  [['done', 'done'], 'met'],
  [undefined, 'unverified']
])('opens the task from its ledger button, given upstream states %p', async (states, text) => {
  render(<Selectable given={controls(states)} />);
  const title = screen.getByRole('button', {name: /Publish/});
  expect(title.getAttribute('aria-pressed')).toBe('false');
  const button = screen.getByRole('button', {name: `Tools 3.1 · ${text}`});
  expect(button.title).toBe('Inspect external prerequisites');
  await userEvent.setup().click(button);
  expect(title.getAttribute('aria-pressed')).toBe('true');
  expect(screen.getByRole('heading', {name: /^Tools 3\.1 · /})).toBeTruthy();
});
