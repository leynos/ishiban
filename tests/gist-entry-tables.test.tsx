/** @file Read Mapsplice v3 entry tables and trailing content while keeping v2 exports readable. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen, within} from '@testing-library/react';
import {Option, Schema} from 'effect';
import {Inspector} from '../src/ui/gist/inspector';
import {Ledger} from '../src/ui/gist/ledger';
import {ExportSchema, type Data} from '../src/ui/gist/model';
import v3Export from './fixtures/mapsplice-export-v3.json';
import {gistControls} from './gist-roadmap-fixtures';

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
  expect(Option.isNone(decode({...v3Export, format_version: 4}))).toBe(true);
  expect(Option.isNone(decode({...v3Export, format_version: 5}))).toBe(true);
});

it('rejects a table whose cells are not text', () => {
  const table = {header: ['Step'], rows: [[1]]};
  const phase = {number: '1', title: 'P', requires: [], steps: [], trailing: []};
  const broken = {...phase, entries: [{key: null, value: '', entries: [], table}]};
  expect(Option.isNone(decode({format_version: 3, phases: [broken]}))).toBe(true);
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
