/** @file Preserve independent selection per repository revision. */
import {useEffect, useMemo, useState, type ReactNode} from 'react';
import type {Task as DraftTask} from '../issue-studio/roadmap';
import type {SavedDraft} from '../issue-studio/roadmap-draft';
import {RevisionPickers, useRevisions, type Scope} from './revisions';
import {Catalogue} from './catalogue';
import {Inspector} from './inspector';
import {indexRoadmap, type Data, type Filter, type Link, type Task} from './model';
import {Views, type Mode} from './views';

export interface PageState {
  selected: string;
  drafts: Map<string, SavedDraft>;
  scroll: number;
}
interface Props {
  scope?: Scope & {anchor?: string};
  data: Data;
  sessions: Map<string, Link>;
  source: ReactNode;
  path: string;
  memory: PageState;
  renderDraft: (task: DraftTask) => ReactNode;
}
/** Include each success criterion and nested detail in the task brief. */
function describe(items: Task['details']): string[] {
  return items.flatMap((item) => [
    `- [${item.state === 'done' ? 'x' : ' '}] ${item.number ?? ''} ${item.title}`,
    ...notes(item.entries),
    ...describe(item.details)
  ]);
}
/** Preserve nested prose on a separate line for each entry. */
function notes(entries: Task['entries']): string[] {
  return entries.flatMap((entry) => [
    entry.key ? `${entry.key}: ${entry.value}` : entry.value,
    ...notes(entry.entries)
  ]);
}
/** Carry the exact phase and step context into the copy-only composer. */
function draftTask(data: Data, task: Task): DraftTask {
  const phase = data.phases.find((p) => p.steps.some((s) => s.tasks.includes(task)));
  const step = phase?.steps.find((s) => s.tasks.includes(task));
  const section = [phase?.title, step?.title, step?.question].filter(Boolean).join(' / ');
  const requirements = task.requires.length > 0 ? [`Requires: ${task.requires.join(', ')}`] : [];
  const lines = [`${task.number} ${task.title}`, ...requirements, ...notes(task.entries), ...describe(task.details)];
  return {
    anchor: task.number,
    title: task.title,
    section,
    done: task.state === 'done',
    lines,
    requires: [...task.requires]
  };
}
/** Record scroll position before a repository change unmounts this document. */
function usePlace(memory: PageState) {
  useEffect(() => {
    const pane = document.querySelector('.gist .studio-main .pane-scroll');
    if (!pane) return;
    pane.scrollTop = memory.scroll;
    const record = () => {
      memory.scroll = pane.scrollTop;
    };
    pane.addEventListener('scroll', record);
    return () => pane.removeEventListener('scroll', record);
  }, [memory]);
}
/** Show the anchor, and focus it when the control that led here has gone, as a graph node has. */
function reveal(anchor: string) {
  const target = document.querySelector(`[id="anchor-${anchor}"]`);
  target?.scrollIntoView({block: 'nearest'});
  if (document.activeElement !== document.body) return;
  target?.querySelector('button')?.focus({preventScroll: true});
}
/** Restore a selected anchor and keep source-derived progress immutable. */
function useControls({data, sessions, memory, scope}: Props) {
  const [selected, select] = useState(memory.selected);
  const [mode, choose] = useState<Mode>('Structured Ledger');
  const [query, search] = useState('');
  const [filter, setFilter] = useState<Filter>('all');
  const {external, ...revisions} = useRevisions(data, scope);
  const index = useMemo(() => indexRoadmap(data, sessions, external), [data, sessions, external]);
  function jump(n: string) {
    choose('Structured Ledger');
    memory.selected = n;
    if (scope) globalThis.history.replaceState(null, '', `#${scope.repository}/${n}`);
    select(n);
    if (!document.querySelector(`[id="anchor-${n}"]`)) {
      search('');
      setFilter('all');
    }
    requestAnimationFrame(() => reveal(n));
  }
  return {
    revisions,
    controls: {index, selected, jump},
    query,
    mode,
    choose,
    filter,
    search,
    setFilter
  };
}
/**
 * Keep the draft beneath the three-pane review surface.
 * @param props Verified source, session links and view-local memory.
 * @returns The catalogue, ledger and inspector with a task composer.
 */
export function Workspace(props: Props) {
  const {data, source, path, renderDraft, memory} = props;
  const {revisions, controls, mode, choose, ...state} = useControls(props);
  usePlace(memory);
  const anchor = props.scope?.anchor;
  useEffect(() => {
    if (anchor && controls.index.nodes.has(anchor)) controls.jump(anchor);
  }, [anchor]);
  const selectedTask = controls.index.tasks.find((task) => task.number === controls.selected);
  return (
    <>
      <div className="studio-shell">
        <Catalogue {...state} source={source} phases={data.phases} index={controls.index} select={controls.jump} />
        <Views
          pickers={<RevisionPickers {...revisions} />}
          {...{data, controls, mode, choose}}
          filter={state.filter}
          query={state.query}
        />
        <Inspector {...{controls, path}} />
      </div>
      <footer className="obs-foot">
        <span>
          <strong>Read only</strong> · Checkboxes show completion in the source roadmap.
        </span>
        <span>Source · Mapsplice v{data.format_version} + Ishiban</span>
      </footer>
      <div id="roadmap-draft" className="issue-studio">
        {selectedTask && <div className="studio-grid draft-layout">{renderDraft(draftTask(data, selectedTask))}</div>}
      </div>
    </>
  );
}
