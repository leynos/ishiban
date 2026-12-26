/** @file Check table rendering and the row-width rule over generated Mapsplice tables. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, within} from '@testing-library/react';
import {Option, Schema} from 'effect';
import fc from 'fast-check';
import {PhrasingTable, SemanticTable} from '../src/ui/gist/entry-table';
import {ExportSchema} from '../src/ui/gist/format';

afterEach(cleanup);

const text = fc.string({maxLength: 6});
/** Generate a table whose body rows all have the header's width. */
const evenTable = fc.integer({min: 1, max: 8}).chain((width) =>
  fc.record({
    header: fc.array(text, {minLength: width, maxLength: width}),
    rows: fc.array(fc.array(text, {minLength: width, maxLength: width}), {maxLength: 20})
  })
);
type Table = {header: string[]; rows: string[][]};

/** Return whether the viewer accepts an export that contains one table. */
function accepts(table: Table) {
  const entry = {key: null, value: '', entries: [], table};
  const phase = {number: '1', title: 'P', requires: [], entries: [entry], steps: [], trailing: []};
  return Option.isSome(Schema.decodeUnknownOption(ExportSchema)({format_version: 3, phases: [phase]}));
}
/** Collect cell text in document order. */
const contents = (cells: Iterable<Element>) => Array.from(cells, (cell) => cell.textContent);

it('renders every header and body cell once, in order, in both layouts', () => {
  fc.assert(
    fc.property(evenTable, (table) => {
      const phrasing = render(<PhrasingTable table={table} />);
      const grid = phrasing.container.firstElementChild;
      expect(contents(grid?.querySelectorAll('strong') ?? [])).toEqual(table.header);
      expect(contents(grid?.querySelectorAll('span') ?? [])).toEqual(table.rows.flat());
      phrasing.unmount();
      const semantic = render(<SemanticTable table={table} />);
      const view = within(semantic.container);
      expect(contents(view.getAllByRole('columnheader'))).toEqual(table.header);
      const [, ...body] = view.getAllByRole('row');
      expect(body.map((row) => contents(row.querySelectorAll('td')))).toEqual(table.rows);
      semantic.unmount();
    }),
    {numRuns: 50}
  );
});

it('accepts even tables and rejects one row of any other width', () => {
  const change = fc.record({at: fc.nat({max: 20}), width: fc.nat({max: 9})});
  fc.assert(
    fc.property(evenTable, change, (table, {at, width}) => {
      fc.pre(width !== table.header.length);
      expect(accepts(table)).toBe(true);
      const ragged = Array.from({length: width}, () => 'cell');
      expect(accepts({...table, rows: table.rows.toSpliced(at, 0, ragged)})).toBe(false);
    })
  );
});
