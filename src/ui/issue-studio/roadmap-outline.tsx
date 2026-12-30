/** @file Present a roadmap's Markdown tasks when it has no structured export. */
import {Schema as S} from 'effect';
import {useEffect, useMemo, useRef, useState, type ComponentProps, type ReactNode} from 'react';
import {useChoice} from '../gist/preferences';
import {outline, type Task} from './roadmap';
import {Draft, type SavedDraft} from './roadmap-draft';

/** Selection and edits for one Markdown document. */
export interface FallbackMemory {
  selectedIndex: number | null;
  drafts: Map<string, SavedDraft>;
}
type Context = ComponentProps<typeof Draft>['context'] & {
  anchor?: string;
  visit?: (number: string, previous: string) => void;
};
interface Props {
  context: Context;
  markdown: string;
  documents: readonly string[] | null | undefined;
  path: string;
  memory: FallbackMemory;
  picker: ReactNode;
  notice: string;
}
const ROW_LIMIT = 500;

/** Prefer a linked task, then the last selection, then the first open task. */
function initialIndex(tasks: readonly Task[], anchor: string | undefined, memory: FallbackMemory): number {
  const linked = tasks.findIndex((task) => task.anchor === anchor);
  if (linked !== -1) return linked;
  if (memory.selectedIndex !== null) return memory.selectedIndex;
  return Math.max(
    0,
    tasks.findIndex((task) => !task.done)
  );
}
/** Match a task on its number, title or section. */
function matches(task: Task, query: string): boolean {
  return [task.anchor, task.title, task.section].join(' ').toLowerCase().includes(query.toLowerCase());
}
/** Only the address update from a local click can disambiguate a shared number. */
function useTaskVisit(
  context: Context,
  tasks: readonly Task[],
  selectedIndex: number,
  select: (index: number) => void
) {
  const pending = useRef<Task | null>(null);
  function choose(task: Task) {
    const changesAddress = context.visit && task.anchor !== context.anchor;
    pending.current = changesAddress ? task : null;
    context.visit?.(task.anchor, tasks[selectedIndex]?.anchor ?? '');
    select(tasks.indexOf(task));
  }
  return {choose, pending};
}
/** Follow links to tasks, and reveal one that the filters would hide. */
function useOutline(context: Context, tasks: readonly Task[], memory: FallbackMemory) {
  const {anchor} = context;
  const [query, setQuery] = useState('');
  const [open, setOpen, showOpen] = useChoice(context, 'openOnly', S.Boolean, true);
  const [selectedIndex, setSelectedIndex] = useState(() => initialIndex(tasks, anchor, memory));
  function select(index: number) {
    memory.selectedIndex = index;
    setSelectedIndex(index);
  }
  const {choose, pending} = useTaskVisit(context, tasks, selectedIndex, select);
  useEffect(() => {
    const clicked = pending.current;
    pending.current = null;
    if (!anchor) return;
    const linked =
      clicked?.anchor === anchor ? tasks.indexOf(clicked) : tasks.findIndex((task) => task.anchor === anchor);
    if (linked === -1) return;
    select(linked);
    if (tasks[linked]?.done) showOpen(false);
    setQuery('');
  }, [anchor, tasks, memory]);
  const visible = tasks.filter((task) => (!open || !task.done) && matches(task, query));
  return {query, setQuery, open, setOpen, selectedIndex, choose, visible};
}
type Outline = ReturnType<typeof useOutline>;

/** Summarize completion and narrow the list. */
function OutlineFilters({tasks, state}: {tasks: readonly Task[]; state: Outline}) {
  const done = tasks.filter((task) => task.done).length;
  return (
    <>
      <label>
        Progress · {done} of {tasks.length} complete
        <progress className="progress progress-primary" value={done} max={Math.max(1, tasks.length)} />
      </label>
      <input
        type="search"
        aria-label="Find task"
        placeholder="Find a task or section"
        value={state.query}
        onChange={(e) => state.setQuery(e.target.value)}
      />
      <label>
        <input type="checkbox" checked={state.open} onChange={(e) => state.setOpen(e.target.checked)} /> Open only
      </label>
    </>
  );
}
/** List a bounded number of matching tasks. */
function OutlineList({tasks, state, choose}: {tasks: readonly Task[]; state: Outline; choose: (task: Task) => void}) {
  const {visible} = state;
  return (
    <div className="ledger-list">
      {visible.slice(0, ROW_LIMIT).map((task) => (
        <div className="ledger-row" key={tasks.indexOf(task)}>
          <button type="button" aria-pressed={tasks[state.selectedIndex] === task} onClick={() => choose(task)}>
            <small>{task.section}</small>
            {task.done ? '✓ ' : ''}
            {task.anchor} {task.title}
          </button>
        </div>
      ))}
      {visible.length === 0 && <p>No matching numbered tasks. Check the source below.</p>}
      {visible.length > ROW_LIMIT && <p>First {ROW_LIMIT} matches shown. Narrow the search.</p>}
    </div>
  );
}
/** Show the selected task's source lines above the link to its prompt. */
function OutlineInspector({task}: {task: Task | undefined}) {
  return (
    <aside className="studio-inspector">
      <div className="pane-bar">Anchor inspector</div>
      <div className="pane-scroll markdown-outline">
        {task && (
          <>
            <h2>{task.section}</h2>
            <pre>{task.lines.join('\n')}</pre>
            <a className="gist-btn" href="#roadmap-draft">
              Draft prompt ↓
            </a>
          </>
        )}
        <p role="status">Full-step prompts require a structured roadmap export.</p>
      </div>
    </aside>
  );
}
/**
 * Show the source even when the document has no recognized checkboxes.
 * @param props Markdown document, page-owned memory and the repository picker.
 * @returns The task outline, its source and the prompt composer.
 */
export function MarkdownOutline(props: Props) {
  const {context, markdown, documents, path, memory, picker, notice} = props;
  const tasks = useMemo(() => outline(markdown), [markdown]);
  const state = useOutline(context, tasks, memory);
  const {selectedIndex} = state;
  const current = tasks[selectedIndex];
  return (
    <>
      <div className="studio-shell">
        <aside className="studio-rail" aria-label="Roadmap catalogue">
          <div className="pane-bar">Roadmap catalogue</div>
          <div className="rail-controls">
            <div className="progress-track" />
            {picker}
            <p className="sync-card" role="status">
              {notice}
            </p>
          </div>
        </aside>
        <section className="studio-main">
          <h2 className="pane-bar">Roadmap tasks</h2>
          <div className="pane-scroll markdown-outline">
            <OutlineFilters tasks={tasks} state={state} />
            <OutlineList tasks={tasks} state={state} choose={state.choose} />
            <details>
              <summary>
                Source · <code>{path}</code>
              </summary>
              <pre>{markdown}</pre>
            </details>
          </div>
        </section>
        <OutlineInspector task={current} />
      </div>
      <div id="roadmap-draft" className="issue-studio">
        <div className="studio-grid draft-layout">
          {current && (
            <Draft
              key={selectedIndex}
              context={context}
              task={current}
              path={path}
              suggestions={documents}
              drafts={memory.drafts}
              draftKey={String(selectedIndex)}
            />
          )}
        </div>
      </div>
    </>
  );
}
