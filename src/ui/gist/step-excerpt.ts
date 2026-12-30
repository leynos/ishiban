/** @file Slice original roadmap Markdown for one complete numbered step. */
import {sourceLines} from '../issue-studio/roadmap-requirements';

interface Heading {
  line: number;
  level: number;
  number: string | null;
}
const heading = /^ {0,3}(#{1,6})\s+(.+)$/u;
const numbered = /^(\d+(?:\.\d+)*)(?:\.)?(?:\s|$)/u;

/** Recognize only source headings outside literal and list content. */
function headings({markdown}: {markdown: string}): Heading[] {
  return [...sourceLines({markdown})].flatMap((row, line) => {
    if (row.literal) return [];
    if (row.place !== 'root') return [];
    const match = heading.exec(row.line);
    if (!match) return [];
    return [parseHeading({match, line})];
  });
}

/** Retain the source position and optional numbered anchor. */
function parseHeading({match, line}: {match: RegExpExecArray; line: number}): Heading {
  return {line, level: match[1]?.length ?? 0, number: numbered.exec(match[2] ?? '')?.[1] ?? null};
}

/** Keep only headings inside the parent before its next sibling. */
function children({all, parent, end}: {all: readonly Heading[]; parent: Heading; end: number}): Heading[] {
  return all.filter((item) => item.line > parent.line && item.line < end);
}

/** Treat duplicate numbered headings as ambiguous source. */
function unique(items: readonly Heading[]): Heading | undefined {
  return items.length === 1 ? items[0] : undefined;
}

/** Keep exact source text while omitting blank padding between sections. */
function joinSections({introduction, section}: {introduction: string; section: string}): string {
  return [introduction, section].filter(Boolean).join('\n\n');
}

/** Reject a selector that is absent or resolves outside the phase depth. */
function validStep(step: Heading | undefined, phase: Heading): step is Heading {
  return Boolean(step && step.level > phase.level);
}

/** Copy the parent introduction and selected step without adjacent sections.
 * @param markdown Original Markdown of the displayed revision.
 * @param phaseNumber Numbered phase from that revision.
 * @param stepNumber Numbered step inside that phase.
 * @returns Exact source Markdown, or null when the headings cannot be verified.
 * @example stepExcerpt({markdown: '## 2. Phase\nIntro\n### 2.1. Step', phaseNumber: '2', stepNumber: '2.1'})
 */
export function stepExcerpt({
  markdown,
  phaseNumber,
  stepNumber
}: {
  markdown: string;
  phaseNumber: string;
  stepNumber: string;
}): string | null {
  const all = headings({markdown});
  const phase = unique(all.filter((item) => item.number === phaseNumber));
  if (!phase) return null;
  const lines = markdown.replaceAll(/\r\n?/gu, '\n').split('\n');
  const phaseEnd = all.find((item) => item.line > phase.line && item.level <= phase.level)?.line ?? lines.length;
  const phaseChildren = children({all, parent: phase, end: phaseEnd});
  const step = unique(phaseChildren.filter((item) => item.number === stepNumber));
  if (!validStep(step, phase)) return null;
  const firstStep = phaseChildren.find((item) => item.level === step.level);
  if (!firstStep) return null;
  const stepEnd = all.find((item) => item.line > step.line && item.level <= step.level)?.line ?? lines.length;
  const introduction = lines.slice(phase.line, firstStep.line).join('\n').trimEnd();
  const section = lines.slice(step.line, stepEnd).join('\n').trimEnd();
  return joinSections({introduction, section});
}
