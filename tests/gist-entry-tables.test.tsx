/** @file Read Mapsplice v3 entry tables and trailing content while keeping v2 exports readable. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen, within} from '@testing-library/react';
import {Option, Schema} from 'effect';
import {Inspector} from '../src/ui/gist/inspector';
import {Ledger} from '../src/ui/gist/ledger';
import {ExportSchema, type Data} from '../src/ui/gist/format';
import {detailText} from '../src/ui/gist/search-text';
import v3Export from './fixtures/mapsplice-export-v3.json';
import {gistControls, withExternalRequires} from './gist-roadmap-fixtures';

afterEach(cleanup);

const decode = Schema.decodeUnknownOption(ExportSchema);

/** Decode the real Mapsplice v3 export generated from a roadmap with tables. */
function tableRoadmap(): Data {
  return Schema.decodeUnknownSync(ExportSchema)(v3Export);
}

it('keeps a version 2 export without tables readable and rejects an unknown version', () => {
  const v2 = {...v3Export, format_version: 2, phases: []};
  expect(Option.isSome(decode(v2))).toBe(true);
  const v2Entry = {key: 'Idea', value: 'Keep Markdown canonical.', entries: []};
  const phase = {number: '1', title: 'P', requires: [], entries: [v2Entry], steps: [], trailing: []};
  expect(Option.isSome(decode({format_version: 2, phases: [phase]}))).toBe(true);
  expect(Option.isNone(decode({...v3Export, format_version: 5}))).toBe(true);
});

it('requires external_requires on tasks in version 4 and rejects it in version 3', () => {
  const external = withExternalRequires(tableRoadmap(), () => []);
  expect(Option.isSome(decode(external))).toBe(true);
  expect(Option.isNone(decode({...external, format_version: 3}))).toBe(true);
  expect(Option.isNone(decode({...v3Export, format_version: 4}))).toBe(true);
});

it('rejects a table whose cells are not text', () => {
  const table = {header: ['Step'], rows: [[1]]};
  const phase = {number: '1', title: 'P', requires: [], steps: [], trailing: []};
  const broken = {...phase, entries: [{key: null, value: '', entries: [], table}]};
  expect(Option.isNone(decode({format_version: 3, phases: [broken]}))).toBe(true);
});

/** Add a table after the phase's last step; its text appears nowhere else. */
function withPhaseTrailing(): Data {
  const data = tableRoadmap();
  const table = {header: ['Postponed work'], rows: [['Translate exports']]};
  const trailing = [{key: null, value: '', entries: [], table}];
  return {...data, phases: data.phases.map((phase) => ({...phase, trailing}))};
}

it('shows a phase trailing table after the phase steps', () => {
  const data = withPhaseTrailing();
  render(<Ledger data={data} controls={gistControls(data, '1.1.1')} filters={{query: '', filter: 'all'}} />);
  const cell = screen.getByRole('cell', {name: 'Translate exports'});
  const lastTask = screen.getByRole('button', {name: /^1\.1\.2 /});
  expect(lastTask.compareDocumentPosition(cell) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

it('finds the phase tasks by text in its trailing table', () => {
  const data = withPhaseTrailing();
  const filters = {query: 'translate exports', filter: 'all'} as const;
  const view = render(<Ledger data={data} controls={gistControls(data, '1.1.1')} filters={filters} />);
  expect(screen.getByRole('button', {name: /^1\.1\.1 /})).toBeTruthy();
  const plain = tableRoadmap();
  view.rerender(<Ledger data={plain} controls={gistControls(plain, '1.1.1')} filters={filters} />);
  expect(screen.queryByRole('button', {name: /^1\.1\.1 /})).toBeNull();
});

it('lists a phase trailing table among its structured entries', () => {
  const data = withPhaseTrailing();
  render(<Inspector controls={gistControls(data, '1')} path="docs/roadmap.md" />);
  const section = screen.getByRole('heading', {name: 'Structured entries'}).parentElement;
  if (!section) throw new Error('Expected a structured entries section');
  expect(within(section).getByRole('cell', {name: 'Translate exports'})).toBeTruthy();
});

it('shows phase tables in the ledger heading and trailing tables with column headers', () => {
  const data = tableRoadmap();
  render(<Ledger data={data} controls={gistControls(data, '1.1.1')} filters={{query: '', filter: 'all'}} />);
  const phase = screen.getByRole('button', {name: /Phase 1/});
  expect(within(phase).getByText('Goal').tagName).toBe('STRONG');
  expect(within(phase).getByText('Read `tables`')).toBeTruthy();
  expect(within(phase).queryByRole('table')).toBeNull();
  const trailing = screen.getByRole('table');
  expect(within(trailing).getByRole('columnheader', {name: 'Deferred scope'})).toBeTruthy();
  expect(within(trailing).getByRole('cell', {name: 'Mapsplice rejects them'})).toBeTruthy();
});

it('finds a task by text in its step trailing table', () => {
  const data = tableRoadmap();
  render(
    <Ledger data={data} controls={gistControls(data, '1.1.1')} filters={{query: 'rejects them', filter: 'all'}} />
  );
  expect(screen.getByRole('button', {name: /^1\.1\.1 /})).toBeTruthy();
});

it('lists step trailing tables among the inspected structured entries', () => {
  const data = tableRoadmap();
  render(<Inspector controls={gistControls(data, '1.1')} path="docs/roadmap.md" />);
  const table = screen.getByRole('table');
  expect(
    within(table)
      .getAllByRole('columnheader')
      .map((cell) => cell.textContent)
  ).toEqual(['Deferred scope', 'Reason']);
  expect(within(table).getByRole('cell', {name: 'Task tables'})).toBeTruthy();
});

it('searches roadmap text and not the key names of the export', () => {
  const data = tableRoadmap();
  const rows = (query: string) => {
    render(<Ledger data={data} controls={gistControls(data, '1.1.1')} filters={{query, filter: 'all'}} />);
    const count = screen.queryAllByRole('button', {name: /^1\.1\.\d /}).length;
    cleanup();
    return count;
  };
  for (const key of ['"table"', 'header', 'rows', 'null', 'requires', 'entries'])
    expect([key, rows(key)]).toEqual([key, 0]);
  for (const text of ['Goals for this phase', 'read `tables`', 'deferred scope'])
    expect([text, rows(text)]).toEqual([text, 2]);
});

it('searches nested notes and details', () => {
  const nested = {key: 'Outer', value: '', entries: [{key: null, value: 'Buried note', entries: []}]};
  const inner = {number: null, title: 'Deep', state: 'open', requires: [], entries: [nested], details: []} as const;
  const outer = {...inner, number: '1.1.1.1', title: 'Shallow', entries: [], details: [inner]};
  expect(detailText([outer])).toEqual(['1.1.1.1', 'Shallow', '', 'Deep', 'Outer', '', '', 'Buried note']);
});

/** Hold one cell in a table below an empty note. */
function noteTable(cell: string) {
  return {key: null, value: '', entries: [], table: {header: ['Note'], rows: [[cell]]}};
}
/** Reduce the fixture to a phase table and a step table, with no task to carry them. */
function withoutTasks(): Data {
  const [phase] = tableRoadmap().phases;
  const [step] = phase?.steps ?? [];
  if (!phase || !step) throw new Error('Expected a phase with a step');
  const bare = {...phase, title: 'Phase with steps', entries: [], trailing: []};
  const notes = {...step, tasks: [], entries: [], trailing: [noteTable('Step note')]};
  const alone = {...bare, number: '2', title: 'Phase alone', steps: [], trailing: [noteTable('Phase note')]};
  return {...tableRoadmap(), phases: [{...bare, steps: [notes]}, alone]};
}

it.each([
  ['', 'all', ['Step note', 'Phase note']],
  ['step note', 'all', ['Step note']],
  ['PHASE NOTE', 'all', ['Phase note']],
  ['phase alone', 'all', ['Phase note']],
  ['1.1', 'all', ['Step note']],
  ['2', 'all', ['Phase note']],
  ['1.1', 'ready', []],
  ['phase with steps', 'all', ['Step note']],
  ['absent', 'all', []],
  ['', 'ready', []],
  ['step note', 'done', []]
] as const)('shows sections without tasks for the search "%s" and filter %s', (query, filter, expected) => {
  const data = withoutTasks();
  render(<Ledger data={data} controls={gistControls(data, '1')} filters={{query, filter}} />);
  expect(screen.queryAllByRole('cell').map((cell) => cell.textContent)).toEqual([...expected]);
});

it('hides a phase with notes when a filter removes all its tasks', () => {
  const data = withPhaseTrailing();
  render(<Ledger data={data} controls={gistControls(data, '1.1.1')} filters={{query: 'absent', filter: 'all'}} />);
  expect(screen.queryByRole('cell', {name: 'Translate exports'})).toBeNull();
});

it.each([
  ['step note', 'all', ['Step note'], 0],
  ['absent', 'all', [], 0],
  ['', 'ready', [], 1]
] as const)('finds a step without tasks beside one with tasks for "%s" and %s', (query, filter, cells, tasks) => {
  const [phase] = withoutTasks().phases;
  const [worked] = tableRoadmap().phases[0]?.steps ?? [];
  if (!phase || !worked) throw new Error('Expected a phase with a step');
  const steps = [{...worked, entries: [], trailing: []}, ...phase.steps.map((step) => ({...step, number: '1.2'}))];
  const data = {...tableRoadmap(), phases: [{...phase, steps}]};
  render(<Ledger data={data} controls={gistControls(data, '1.1.1')} filters={{query, filter}} />);
  expect(screen.queryAllByRole('cell').map((cell) => cell.textContent)).toEqual([...cells]);
  expect(screen.queryAllByRole('button', {name: /^1\.1\.\d /})).toHaveLength(tasks);
});

it('gives column headers to a table nested below a trailing note', () => {
  const table = {header: ['Nested'], rows: [['Inner cell']]};
  const inner = {key: null, value: '', entries: [], table};
  const data = tableRoadmap();
  const trailing = [{key: 'Outer', value: '', entries: [inner]}];
  const phases = data.phases.map((phase) => ({...phase, trailing}));
  render(
    <Ledger data={{...data, phases}} controls={gistControls(data, '1.1.1')} filters={{query: '', filter: 'all'}} />
  );
  expect(screen.getByRole('columnheader', {name: 'Nested'})).toBeTruthy();
});
