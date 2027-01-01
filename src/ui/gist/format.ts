/** @file Decode Mapsplice v2–v4 exports into validated roadmap values. */
import {Schema as S} from 'effect';

/** A GFM table from phase or step content, normalized by Mapsplice to the header width. */
export interface EntryTable {
  readonly header: readonly string[];
  readonly rows: readonly (readonly string[])[];
}
// Mapsplice pads or trims every row to the header width. A row of another width
// would shift the cells after it in the ledger grid, so refuse the export.
const TableSchema = S.Struct({header: S.Array(S.String), rows: S.Array(S.Array(S.String))}).check(
  S.makeFilter(({header, rows}) => rows.every((row) => row.length === header.length))
);
export interface Entry {
  readonly key: string | null;
  readonly value: string;
  readonly entries: readonly Entry[];
  // Version 3 declares `table` on every entry; version 2 predates it, so an
  // older installed exporter still decodes and simply has no tables.
  readonly table?: EntryTable | null;
}
const EntrySchema: S.Codec<Entry, Entry> = S.Struct({
  key: S.NullOr(S.String),
  value: S.String,
  entries: S.Array(S.suspend(() => EntrySchema)),
  table: S.optionalKey(S.NullOr(TableSchema))
});
const anchor = S.String.check(S.isPattern(/^\d+(?:\.\d+)*$/));
const fields = {title: S.String, requires: S.Array(anchor), entries: S.Array(EntrySchema)};
const state = S.Literals(['open', 'done']);
export interface Detail {
  readonly number: string | null;
  readonly title: string;
  readonly state: 'open' | 'done';
  readonly requires: readonly string[];
  readonly entries: readonly Entry[];
  readonly details: readonly Detail[];
}
const DetailSchema: S.Codec<Detail, Detail> = S.Struct({
  ...fields,
  number: S.NullOr(anchor),
  state,
  details: S.Array(S.suspend(() => DetailSchema))
});
const selector = S.Struct({
  project: S.String.check(S.isPattern(/^[a-zA-Z][a-zA-Z0-9_-]*$/)),
  start: anchor,
  end: S.NullOr(anchor)
});
const TaskSchema = S.Struct({
  ...fields,
  external_requires: S.optionalKey(S.Array(selector)),
  number: anchor,
  state,
  details: S.Array(DetailSchema)
});
const StepSchema = S.Struct({
  ...fields,
  number: anchor,
  question: S.NullOr(S.String),
  tasks: S.Array(TaskSchema),
  trailing: S.Array(EntrySchema)
});
const PhaseSchema = S.Struct({...fields, number: anchor, steps: S.Array(StepSchema), trailing: S.Array(EntrySchema)});
/** Mapsplice export versions this viewer reads; v4 adds project-qualified selectors. */
export const FORMAT_VERSIONS = [2, 3, 4] as const;
export const ExportSchema = S.Struct({format_version: S.Literals(FORMAT_VERSIONS), phases: S.Array(PhaseSchema)}).check(
  S.makeFilter((doc) =>
    doc.phases.every((p) =>
      p.steps.every((s) => s.tasks.every((t) => (doc.format_version === 4) === (t.external_requires !== undefined)))
    )
  )
);
export type Data = typeof ExportSchema.Type;
export type Task = typeof TaskSchema.Type;
export type Phase = typeof PhaseSchema.Type;
export type Step = typeof StepSchema.Type;
export type NumberedDetail = Detail & {readonly number: string};
export type Anchor = Task | Phase | Step | NumberedDetail;
