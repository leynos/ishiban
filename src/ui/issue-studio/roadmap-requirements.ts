/** @file Find task-owned prerequisites in the supported Markdown outline. */
const nestedCheckbox = /^\s*[-*+]\s+\[[ xX]\]\s+/;
const bullet = /^\s*[-*+]\s/;
const anchorReference = /(?<![\d.])\d+(?:\.\d+)*(?!\d|\.\d|\.\.)/g;

interface SourceRow {
  line: string;
  literal: boolean;
}
interface Clause {
  indent: number;
  text: string;
}

/** A shorter fence cannot close a longer example. */
function nextFence({fence, marker, line}: {fence: string; marker: string | undefined; line: string}) {
  if (!fence) return marker ?? '';
  if (!marker?.startsWith(fence)) return fence;
  return marker === line.trim() ? '' : fence;
}

/**
 * Keep fence contents as source while making their literal status explicit.
 * @param markdown Source Markdown containing tasks and optional fenced examples.
 * @returns Rows whose literal flag is true inside fences.
 * @example
 * sourceLines({markdown: '~~~\nRequires 1\n~~~'}) yields a literal Requires row.
 */
export function* sourceLines({markdown}: {markdown: string}): Generator<SourceRow> {
  let fence = '';
  for (const line of markdown.split(/\r?\n/)) {
    const marker = /^\s*(`{3,}|~{3,})/.exec(line)?.[1];
    if (fence || marker) {
      yield {line, literal: true};
      fence = nextFence({fence, marker, line});
      continue;
    }
    yield {line, literal: false};
  }
}

/** Resume parent content only when a nonblank line returns to its indentation. */
function returnsToParent({row, nestedIndent}: {row: SourceRow; nestedIndent: number | null}): boolean {
  if (nestedIndent === null || !row.line.trim()) return false;
  return row.line.length - row.line.trimStart().length <= nestedIndent;
}

/** A root checkbox begins the task; subsequent checkboxes own their content. */
function startsNested({row, index}: {row: SourceRow; index: number}): boolean {
  if (index === 0) return false;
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
    return currentIndent ?? row.line.length - row.line.trimStart().length;
  }
  return currentIndent;
}

/** Yield only the selected task's own source lines. */
function* ownedLines({lines}: {lines: readonly string[]}): Generator<SourceRow> {
  let nestedIndent: number | null = null;
  for (const [index, row] of [...sourceLines({markdown: lines.join('\n')})].entries()) {
    if (row.literal) continue;
    nestedIndent = nextNestedIndent({row, index, nestedIndent});
    if (nestedIndent === null) yield row;
  }
}

/** Remove syntax that cannot own a roadmap dependency. */
function readableRequirement({line}: SourceRow): string {
  return line
    .replaceAll(/`+[^`\n]*?`+/g, '')
    .replaceAll(/\]\([^)]*\)/g, ']')
    .replaceAll(/<[^>]*>/g, '')
    .replaceAll(/§\s*\d+(?:\.\d+)*/g, '');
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
  return row.line.length - row.line.trimStart().length > clause.indent;
}

/** Commit a completed clause before starting another one. */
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
  if (active !== null && continues({clause: active, row})) {
    return {indent: active.indent, text: `${active.text} ${text}`};
  }
  if (active !== null) collectReferences({clause: active, found});
  const match = /\bRequires\b:?\s*(.*)$/i.exec(text);
  return match ? {indent: row.line.length - row.line.trimStart().length, text: match[1] ?? ''} : null;
}

/**
 * Keep first-occurrence order for task-owned Requires clauses in one source pass.
 * @param lines Source lines from one selected top-level task, including details.
 * @returns Distinct task-owned prerequisite anchors in source order.
 * @example
 * taskRequirements({lines: ['- [ ] 1.1.1 Ship', '  - Requires 1 and 1.1']}) returns ['1', '1.1'].
 */
export function taskRequirements({lines}: {lines: readonly string[]}): string[] {
  const found = new Set<string>();
  let active: Clause | null = null;
  for (const row of ownedLines({lines})) active = advanceClause({active, row, found});
  if (active !== null) collectReferences({clause: active, found});
  return [...found];
}
