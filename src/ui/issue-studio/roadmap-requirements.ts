/** @file Find task-owned prerequisites in the supported Markdown outline. */
import {type Place, textColumn, trackIndentation} from './roadmap-indentation';

const nestedCheckbox = /^\s*[-*+]\s+\[[ xX]\]\s+/;
const bullet = /^\s*[-*+]\s/;
const startsNothing: ReadonlySet<Place> = new Set<Place>(['code', 'wrapped']);
const anchorReference = /(?<![\d.])\d+(?:\.\d+)*(?!\d|\.\d|\.\.)/g;

/** One source line, which is `literal` in a comment, fence or indented code. */
export interface SourceRow {
  line: string;
  literal: boolean;
  place: Place;
}
interface Clause {
  indent: number;
  text: string;
}

interface Fence {
  marker: string;
  column: number;
  place: Place;
}

/** A marker inside indented code or wrapped prose cannot start a fence. */
function openingFence({line, place, column}: {line: string; place: Place; column: number}): Fence | undefined {
  // A comment can contain examples with unmatched code fences and list markers.
  if (/^ {0,3}<!--/u.test(line)) return {marker: '<!--', column: 0, place};
  if (startsNothing.has(place)) return undefined;
  const marker = /^\s*(`{3,}|~{3,})/.exec(line)?.[1];
  return marker ? {marker, column, place} : undefined;
}

/** An empty line stays in a fenced item even when the source has no padding. */
function insideContainer(line: string, fence: Fence): boolean {
  return !line.trim() || textColumn(line) >= fence.column;
}

/** A closing run must match its opener and sit within three columns of the container. */
function closesFence(line: string, fence: Fence): boolean {
  if (fence.marker === '<!--') return line.includes('-->');
  if (textColumn(line) - fence.column > 3) return false;
  const run = line.trim();
  return run.startsWith(fence.marker) && /^(?:~+|`+)$/.test(run);
}

/** Release a block at its terminator, including a complete single-line comment. */
function afterLine(line: string, fence: Fence): Fence | undefined {
  return closesFence(line, fence) ? undefined : fence;
}

/**
 * Keep code as source while making its literal status explicit.
 * @param markdown Source Markdown containing tasks and optional fenced examples.
 * @returns Rows whose literal flag is true inside comments, fences and indented code.
 * @example
 * sourceLines({markdown: '~~~\nRequires 1\n~~~'}) yields a literal Requires row.
 */
export function* sourceLines({markdown}: {markdown: string}): Generator<SourceRow> {
  const placeOf = trackIndentation();
  let fence: Fence | undefined;
  for (const line of markdown.split(/\r?\n/)) {
    // Blank lines stay inside the fence. A dedent ends the containing item
    // and the same line can immediately start a sibling task or another fence.
    if (fence && insideContainer(line, fence)) {
      yield {line, literal: true, place: fence.place};
      fence = afterLine(line, fence);
      continue;
    }
    const {place, column} = placeOf(line);
    fence = openingFence({line, place, column});
    yield {line, literal: Boolean(fence) || place === 'code', place};
    if (fence?.marker === '<!--') fence = afterLine(line, fence);
  }
}

/** Resume parent content only when a nonblank line returns to its indentation. */
function returnsToParent({row, nestedIndent}: {row: SourceRow; nestedIndent: number | null}): boolean {
  if (nestedIndent === null || row.place === 'wrapped') return false;
  if (!row.line.trim()) return false;
  return textColumn(row.line) <= nestedIndent;
}

/** A root checkbox begins the task; subsequent checkboxes own their content. */
function startsNested({row, index}: {row: SourceRow; index: number}): boolean {
  if (index === 0 || row.place === 'wrapped') return false;
  return nestedCheckbox.test(row.line);
}

/** Track which nested checkbox owns the following indented lines. */
function nextNestedIndent({
  row,
  index,
  nestedIndent
}: {
  row: SourceRow;
  index: number;
  nestedIndent: number | null;
}): number | null {
  const currentIndent = returnsToParent({row, nestedIndent}) ? null : nestedIndent;
  if (startsNested({row, index})) {
    return currentIndent ?? textColumn(row.line);
  }
  return currentIndent;
}

/** Yield only the selected task's own source lines. */
function* ownedLines({rows}: {rows: readonly SourceRow[]}): Generator<SourceRow> {
  let nestedIndent: number | null = null;
  for (const [index, row] of rows.entries()) {
    if (row.literal) continue;
    nestedIndent = nextNestedIndent({row, index, nestedIndent});
    if (nestedIndent === null) yield row;
  }
}

/** Find the index after a link destination's closing parenthesis, or null. */
function destinationEnd({text, start}: {text: string; start: number}): number | null {
  let depth = 1;
  for (const {0: token, index} of text.slice(start).matchAll(/\\.|[()]/g)) {
    if (token === '(') depth += 1;
    if (token === ')') depth -= 1;
    if (depth === 0) return start + index + 1;
  }
  return null;
}

/** Keep each link's visible text without its destination. */
function withoutDestinations(line: string): string {
  let kept = '';
  let from = 0;
  for (const {index} of line.matchAll(/\]\(/g)) {
    if (index < from) continue;
    const end = destinationEnd({text: line, start: index + 2});
    if (end === null) break;
    kept += line.slice(from, index + 1);
    from = end;
  }
  return kept + line.slice(from);
}

/** Remove syntax that cannot own a roadmap dependency. */
function readableRequirement({line}: SourceRow): string {
  // Only a run of the same length closes a code span. An angled destination can
  // hold an unbalanced parenthesis, so remove those before the links.
  const text = line.replaceAll(/(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)/g, '').replaceAll(/<[^>]*>/g, '');
  return withoutDestinations(text).replaceAll(/§\s*\d+(?:\.\d+)*/g, '');
}

/** Keep punctuation and prose after a complete Requires clause out of the summary. */
function clauseOnly({text}: Clause): string {
  const semicolon = text.split(';', 1)[0] ?? '';
  return semicolon.split(/\.(?=\s+[^\d\s])/u, 1)[0] ?? '';
}

/** Record each anchor once, preserving its first occurrence. */
function collectReferences({clause, found}: {clause: Clause; found: Set<string>}): void {
  for (const anchor of clauseOnly(clause).match(anchorReference) ?? []) found.add(anchor);
}

/** A wrapped clause continues only with deeper non-bullet source lines. */
function continues({clause, row}: {clause: Clause; row: SourceRow}): boolean {
  if (bullet.test(row.line)) return false;
  return textColumn(row.line) > clause.indent;
}

/** Split a line at the clause that it starts, if there is one. */
function startedClause({row, text}: {row: SourceRow; text: string}) {
  const [before = '', after] = text.split(/\bRequires\b:?\s*(.*)$/i);
  return {before, next: after === undefined ? null : {indent: textColumn(row.line), text: after}};
}

/** Add wrapped text to its clause, up to any clause that the same line starts. */
function extended({clause, row, text}: {clause: Clause; row: SourceRow; text: string}): Clause {
  return continues({clause, row}) ? {...clause, text: `${clause.text} ${text}`} : clause;
}

/** Commit a completed clause before starting another one, even on a wrapped line. */
function advanceClause({
  active,
  row,
  found
}: {
  active: Clause | null;
  row: SourceRow;
  found: Set<string>;
}): Clause | null {
  const text = readableRequirement(row);
  const {before, next} = startedClause({row, text});
  if (active === null) return next;
  const clause = extended({clause: active, row, text: before});
  const isWrapped = clause !== active;
  if (isWrapped && next === null) return clause;
  collectReferences({clause, found});
  return next && (isWrapped ? {...next, indent: active.indent} : next);
}

/**
 * Keep first-occurrence order for task-owned Requires clauses in one source pass.
 * @param rows Rows of one selected top-level task, including details.
 * @returns Distinct task-owned prerequisite anchors in source order.
 * @example
 * With rows from '- [ ] 1.1.1 Ship' and '  - Requires 1 and 1.1', returns ['1', '1.1'].
 */
export function taskRequirements({rows}: {rows: readonly SourceRow[]}): string[] {
  const found = new Set<string>();
  let active: Clause | null = null;
  for (const row of ownedLines({rows})) active = advanceClause({active, row, found});
  if (active !== null) collectReferences({clause: active, found});
  return [...found];
}
