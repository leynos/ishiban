/** @file Extract a conservative task outline from Markdown when export is unavailable. */
export interface Task {
  anchor: string;
  title: string;
  section: string;
  done: boolean;
  lines: string[];
  requires: string[];
}
const checkbox = /^\s*[-*+]\s+\[([ xX])\]\s+([0-9]+(?:\.[0-9]+){2,})\.?\s+(.+)/;
const heading = /^(#{1,3})\s+(.+)/;
const requirement = /^\s*(?:[-*]\s+)?\**Requires\**:\**\s*(.*)/i;
/** A shorter fence cannot close a longer example. */
function nextFence(fence: string, marker: string | undefined, line: string) {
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
      fence = nextFence(fence, marker, line);
      continue;
    }
    yield {line, literal: false};
  }
}
/** Start a task in its current section. */
function newTask(match: RegExpExecArray, headings: string[]): Task {
  return {
    anchor: match[2] ?? '',
    title: match[3] ?? '',
    section: headings.filter(Boolean).join(' / '),
    done: match[1] !== ' ',
    lines: [],
    requires: []
  };
}
/**
 * Keep source order and context, including hard-wrapped task details.
 * @param markdown Source such as "- [ ] 1.2.3 Ship".
 * @returns Tasks with directly stated dependency anchors.
 */
export function outline(markdown: string) {
  const tasks: Task[] = [];
  const headings: string[] = [];
  let current: Task | undefined;
  for (const {line, literal} of sourceLines(markdown)) {
    if (literal) {
      current?.lines.push(line);
      continue;
    }
    const section = heading.exec(line);
    if (section) {
      setSection(headings, section);
      current = undefined;
      continue;
    }
    const match = checkbox.exec(line);
    if (match) {
      current = newTask(match, headings);
      tasks.push(current);
    }
    appendDetail(current, line);
  }
  return tasks;
}

/** Replace the current heading and clear any nested headings. */
function setSection(headings: string[], section: RegExpExecArray) {
  headings.length = (section[1]?.length ?? 1) - 1;
  headings.push(section[2] ?? '');
}

/** Ignore introductory prose before the first checkbox. */
function appendDetail(task: Task | undefined, line: string) {
  if (task === undefined) return;
  task.lines.push(line);
  const requires = requirement.exec(line)?.[1];
  if (requires) task.requires.push(...(requires.match(/\b\d+(?:\.\d+)+\b/g) ?? []));
}
