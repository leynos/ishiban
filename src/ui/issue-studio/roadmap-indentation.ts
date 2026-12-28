/** @file Tell a list item's content from an indented code block. */
const marker = /^([-*+]|\d{1,9}[.)])(?:\s|$)/;
const tabStop = 4;
// None of a blank line, a heading and a fence leaves a paragraph open.
const prose = /^(?!\s*#{1,6}(?:\s|$))(?!\s*(?:`{3}|~{3}))\s*\S/;

/**
 * Where a line belongs. A `root` line is outside every list item, and an `item`
 * line is inside one. A `wrapped` line continues a paragraph either lazily
 * or too deeply to start another block, and `code` is an indented code block.
 */
export type Place = 'root' | 'item' | 'wrapped' | 'code';

/** The content columns of the open items, and what the last line was. */
interface Context {
  open: number[];
  isParagraph: boolean;
  place: Place;
}

/**
 * Find the column at which the text starts, expanding tabs as Markdown does.
 * Compare indentation with this, because one tab can equal several spaces.
 * @param line Source text whose leading spaces and tabs are measured.
 * @param start Column at which that text begins, which decides its tab stops.
 * @returns The zero-based column of the first other character.
 * @example
 * textColumn('\t- Ship') and textColumn('    - Ship') both return 4.
 */
export function textColumn(line: string, start = 0): number {
  let width = start;
  for (const character of line) {
    if (character === '\t') width += tabStop - (width % tabStop);
    else if (character === ' ') width += 1;
    else break;
  }
  return width;
}
/** Find the column at which an item's own content starts, or null for other text. */
function contentColumn(line: string, indent: number): number | null {
  const text = line.trimStart();
  const match = marker.exec(text);
  if (!match) return null;
  const bullet = match[1] ?? '';
  const end = indent + bullet.length;
  const rest = text.slice(bullet.length);
  // An empty item, or one that starts with indented code, has one column of padding.
  if (!rest.trim()) return end + 1;
  const column = textColumn(rest, end);
  return column - end > tabStop ? end + 1 : column;
}

/** Close the items that a line leaves; wrapped text may stay in one from any column. */
function stillOpen(open: number[], {indent, isWrapped}: {indent: number; isWrapped: boolean}): number[] {
  return isWrapped ? open : open.filter((column) => column <= indent);
}

/** A paragraph may continue to the left of its item, as in "- Notes\ncontinued". */
function isLazy(open: number[], indent: number): boolean {
  return indent < (open.at(-1) ?? 0);
}

/** Four columns beyond the innermost item hold code or wrapped text, never a new item. */
function isDeep(open: number[], indent: number): boolean {
  return indent - (open.at(-1) ?? 0) >= tabStop;
}

/** Text inside any open item belongs to that item. */
function placeWithin(open: number[]): Place {
  return open.length > 0 ? 'item' : 'root';
}

/** Move past one line: place it, then remember any item or paragraph that it starts. */
function follow(before: Context, line: string): Context {
  const isParagraph = prose.test(line);
  if (!line.trim()) return {...before, isParagraph, place: placeWithin(before.open)};
  const indent = textColumn(line);
  const content = contentColumn(line, indent);
  const isWrapped = before.isParagraph && isParagraph && content === null;
  const open = stillOpen(before.open, {indent, isWrapped});
  // Code opens no paragraph, and wrapped text stays in the one it continues.
  if (isDeep(open, indent)) return {...before, open, place: before.isParagraph ? 'wrapped' : 'code'};
  // Lazy continuation can fall short of the item's content column.
  if (isLazy(open, indent)) return {...before, place: 'wrapped'};
  return {isParagraph, open: content === null ? open : [...open, content], place: placeWithin(open)};
}

/**
 * Follow the open list items through a document, one source line at a time.
 * Pass the line that opens a fence, but skip its contents.
 * @returns A function that reports the line's place and innermost content column.
 * @example
 * trackIndentation()('    - [ ] 1.2.3 Example').place returns 'code', because no list is open.
 */
export function trackIndentation() {
  let context: Context = {open: [], isParagraph: false, place: 'root'};
  return (line: string) => {
    context = follow(context, line);
    return {place: context.place, column: context.open.at(-1) ?? 0};
  };
}
