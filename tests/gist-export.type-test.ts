/** @file Compile-time contracts for the roadmap export versions and entry tables. */
import type {Data, Entry, EntryTable} from '../src/ui/gist/format';

export const versions: readonly Data['format_version'][] = [2, 3, 4];
// @ts-expect-error -- The browser decodes only the versions that it can show.
export const laterVersion: Data['format_version'] = 5;
// @ts-expect-error -- The version is a number, as in the exported JSON.
export const textVersion: Data['format_version'] = '3';

const table: EntryTable = {header: ['Item'], rows: [['Export tables']]};
export const versionTwoEntry: Entry = {key: null, value: '', entries: []};
export const emptyEntry: Entry = {key: null, value: '', entries: [], table: null};
export const tableEntry: Entry = {key: null, value: '', entries: [], table};
// @ts-expect-error -- A header holds only text.
export const numericHeader: EntryTable = {header: [1], rows: []};
// @ts-expect-error -- A cell holds only text.
export const numericCell: EntryTable = {header: ['Item'], rows: [[1]]};
// @ts-expect-error -- A table always has rows, even when there are none to show.
export const missingRows: EntryTable = {header: ['Item']};
