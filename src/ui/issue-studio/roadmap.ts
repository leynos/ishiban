/** @file Extract a conservative task outline from Markdown when export is unavailable. */
export interface Section {
  level: number;
  number: string;
  title: string;
  heading: string;
  intro: string;
}
export interface Task {
  sections?: Section[];
  anchor: string;
  title: string;
  section: string;
  done: boolean;
  lines: string[];
  requires: string[];
}
const checkbox = /^\s*[-*+]\s+\[([ xX])\]\s+([0-9]+(?:\.[0-9]+){2,})\.?\s+(.+)/;
const heading = /^(#{1,6})\s+(.+)/;
const requirement = /^\s*(?:[-*]\s+)?\**Requires\**:?\**\s*(.*)/i;
/** A shorter fence cannot close a longer example. */
function nextFence({fence, marker, line}: {fence: string; marker: string | undefined; line: string}) {
  if (!fence) return marker ?? '';
  if (!marker?.startsWith(fence)) return fence;
  return marker === line.trim() ? '' : fence;
}
/** Keep fence contents as source but never interpret them as tasks. */
function* sourceLines(markdown: string) {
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
/** Match the vault plugin's numbered phase and step selection. */
function context(headings: Section[], anchor: string) {
  const parents = headings.filter((s) => s.number && anchor.startsWith(`${s.number}.`));
  return parents.length > 0 ? parents : headings.filter((s) => s.level > 1);
}
/** Keep nested checkboxes as evidence within the selected top-level task. */
function taskFrom(lines: string[], match: RegExpExecArray, headings: Section[]): Task {
  const anchor = match[2] ?? '';
  const title = wrappedTitle(lines, match[3]);
  const requires = lines.flatMap((line) => requirement.exec(line)?.[1]?.match(/\b\d+(?:\.\d+)+\b/g) ?? []);
  return {
    anchor,
    title,
    done: match[1] !== ' ',
    lines,
    requires,
    sections: context(headings, anchor).map((s) => ({...s, intro: s.intro.trim()})),
    section: headings.map((h) => h.heading.replace(/^#+\s+/, '')).join(' / ')
  };
}
/** Join only hard-wrapped top-level task title lines. */
function wrappedTitle(lines: string[], first: string | undefined) {
  const title = [first];
  for (const line of lines.slice(1)) {
    if (!/^\s+[^\s*+\-#>`]/.test(line)) break;
    title.push(line.trim());
  }
  return title.join(' ');
}
/** Preserve introductory prose until the first child heading or task. */
function sectionFrom(match: RegExpExecArray): Section {
  const raw = match[2] ?? '';
  const parts = /^(\d+(?:\.\d+)*)\.?\s+(.*)$/.exec(raw);
  return {
    level: match[1]?.length ?? 1,
    number: parts?.[1] ?? '',
    title: parts?.[2] ?? raw,
    heading: match[0],
    intro: ''
  };
}
/** Include child bullets and blank lines until the next sibling. */
function blockFrom(rows: Array<{line: string}>, start: number, line: string) {
  const block = [line];
  const indent = line.length - line.trimStart().length;
  for (let i = start + 1; i < rows.length; i++) {
    const next = rows[i]?.line ?? '';
    if (next.trim() && next.length - next.trimStart().length <= indent) break;
    block.push(next);
  }
  while (!block.at(-1)?.trim()) block.pop();
  return block;
}
/** Drop sibling sections and retain only the current ancestors. */
function pushHeading(headings: Section[], match: RegExpExecArray) {
  const section = sectionFrom(match);
  while ((headings.at(-1)?.level ?? 0) >= section.level) headings.pop();
  headings.push(section);
  return section;
}
/** Do not treat fenced examples as real headings or tasks. */
function classify(row: {literal: boolean; line: string}) {
  if (row.literal) return {};
  return {section: heading.exec(row.line), match: checkbox.exec(row.line)};
}
/** Exclude vault source markers from introductory paragraphs. */
function appendIntro(intro: Section | undefined, line: string) {
  if (intro && !/^\s*\[\]\(/.test(line)) intro.intro += `${line}\n`;
}
/**
 * Keep source order and context, including hard-wrapped task details.
 * @param markdown Source such as "- [ ] 1.2.3 Ship".
 * @returns Tasks with directly stated dependency anchors.
 */
export function outline(markdown: string) {
  const tasks: Task[] = [];
  const headings: Section[] = [];
  const rows = [...sourceLines(markdown)];
  let intro: Section | undefined;
  let skip = 0;
  for (const [i, row] of rows.entries()) {
    if (i < skip) continue;
    const {section, match} = classify(row);
    if (section) intro = pushHeading(headings, section);
    else if (match) {
      intro = undefined;
      const block = blockFrom(rows, i, row.line);
      skip = i + block.length;
      tasks.push(taskFrom(block, match, headings));
    } else appendIntro(intro, row.line);
  }
  return tasks;
}
