/** @file Tell a list item's content from an indented code block. */
const marker = /^([-*+]|\d{1,9}[.)])(?:\s|$)/;
const tabStop = 4;
// Neither a blank line nor a heading leaves a paragraph open.
const prose = /^(?!#{1,6}\s)\s*\S/;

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

/**
 * Follow the open list items through a document, one source line at a time.
 * Four columns beyond the innermost item hold code or wrapped text, never a new item.
 * Skip lines inside fences.
 * @returns A function that reports whether its line is indented that far.
 * @example
 * trackIndentation()('    - [ ] 1.2.3 Example') returns true, because no list is open.
 */
export function trackIndentation() {
  let open: number[] = [];
  let isParagraph = false;
  /** Report code or wrapped text, then remember any item that the line starts. */
  return (line: string): boolean => {
    const wasParagraph = isParagraph;
    isParagraph = prose.test(line);
    if (!line.trim()) return false;
    const indent = textColumn(line);
    const content = contentColumn(line, indent);
    open = stillOpen(open, {indent, isWrapped: wasParagraph && isParagraph && content === null});
    if (indent - (open.at(-1) ?? 0) >= tabStop) return true;
    if (content !== null) open.push(content);
    return false;
  };
}
