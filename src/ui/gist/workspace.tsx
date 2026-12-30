/** @file Preserve independent selection per repository revision. */
import {Schema as S} from 'effect';
import {useHeatmap} from './use-heatmap';
import type {Portfolio} from './unlocks';
import {useChoice} from './preferences';
import {useEffect, useMemo, useRef, useState, type ReactNode} from 'react';
import type {Task as DraftTask} from '../issue-studio/roadmap';
import type {SavedDraft} from '../issue-studio/roadmap-draft';
import {RevisionPickers, useRevisions, type Scope} from './revisions';
import {Catalogue} from './catalogue';
import {Inspector} from './inspector';
import type {Data, Phase, Step, Task} from './format';
import {indexRoadmap, filters, type Link} from './model';
import {Views, modes} from './views';
import {isAnchorShown} from './search-text';
import {openAnchorStep, toggleStep} from './step-disclosure';

export interface PageState {
  selected: string;
  drafts: Map<string, SavedDraft>;
  scroll: number;
  expandedSteps?: Map<string, boolean>;
}
interface Props {
  scope?: Scope & {
    portfolio?: Portfolio;
    anchor?: string;
    visit?: (number: string, previous: string) => void;
    replaceAddressForLeave?: (previous: string) => void;
  };
  data: Data;
  sessions: Map<string, Link>;
  source: ReactNode;
  path: string;
  memory: PageState;
  renderDraft: (task: DraftTask) => ReactNode;
  renderStepDraft?: (phase: Phase, step: Step) => ReactNode;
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
/** Focus the anchor when the control that led here has gone, as a graph node has. */
function focusIfLost(anchor: string) {
  if (document.activeElement !== document.body) return;
  document.querySelector(`[id="anchor-${anchor}"]`)?.querySelector('button')?.focus({preventScroll: true});
}
/** Find the ledger row or the graph box of one anchor. */
const anchorSelector = (number: string, isLedger: boolean) =>
  isLedger ? `[id="anchor-${number}"]` : `.dag-node[href="#anchor-${number}"]`;

/** Scroll after React has shown a row that a filter was hiding. */
function scrollToAnchor(selector: string) {
  requestAnimationFrame(() => document.querySelector(selector)?.scrollIntoView({block: 'nearest'}));
}
/** Report the task on screen to the page, which owns browser history. */
function leaving(scope: Props['scope'], selected: string) {
  return () => scope?.replaceAddressForLeave?.(selected);
}
/** Restore a selected anchor and keep source-derived progress immutable. */
function useControls({data, sessions, memory, scope}: Props) {
  const [selected, select] = useState(memory.selected);
  const localHeadingJump = useRef<string | null>(null);
  const [expandedSteps, setExpandedSteps] = useState(() => memory.expandedSteps ?? new Map<string, boolean>());
  const [mode, choose] = useChoice(scope, 'view', S.Literals(modes), 'Structured Ledger');
  const [query, search] = useState('');
  const [filter, setFilter, revealAll] = useChoice(scope, 'filter', S.Literals(filters), 'all');
  const {external, releases, ...revisions} = useRevisions(data, scope);
  const index = useMemo(() => indexRoadmap(data, sessions, external), [data, sessions, external]);
  const heatmap = useHeatmap(scope, index, releases);
  function chooseStep(step: Step) {
    const next = toggleStep(index, expandedSteps, step);
    memory.expandedSteps = next;
    setExpandedSteps(next);
  }
  function jump(n: string, shouldExpandStep = true) {
    localHeadingJump.current = shouldExpandStep ? null : n;
    scope?.visit?.(n, memory.selected);
    choose('Structured Ledger');
    reveal(n, true, shouldExpandStep);
    requestAnimationFrame(() => focusIfLost(n));
  }
  function reveal(n: string, ledger = mode === 'Structured Ledger', shouldExpandStep = true) {
    memory.selected = n;
    select(n);
    const next = openAnchorStep(data, index, expandedSteps, {
      anchor: n,
      isLedger: ledger,
      shouldExpand: shouldExpandStep
    });
    memory.expandedSteps = next;
    setExpandedSteps(next);
    const destination = anchorSelector(n, ledger);
    if (ledger) {
      const isShown = document.querySelector(destination) || isAnchorShown(data, index, {query, filter}, n);
      if (!isShown) {
        search('');
        revealAll('all');
      }
    }
    scrollToAnchor(destination);
  }
  const anchor = scope?.anchor;
  useEffect(() => {
    // Changing views repeats the same address. Only navigation supersedes
    // a heading toggle, including an explicit catalogue jump to that step.
    if (localHeadingJump.current === anchor) return;
    localHeadingJump.current = null;
    if (anchor && index.nodes.has(anchor)) reveal(anchor, mode === 'Structured Ledger');
  }, [anchor, mode]);
  return {
    revisions,
    controls: {index, selected, jump, heatmap, expandedSteps, toggleStep: chooseStep, leave: leaving(scope, selected)},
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
  const {data, source, path, renderDraft, renderStepDraft, memory} = props;
  const {revisions, controls, mode, choose, ...state} = useControls(props);
  usePlace(memory);
  const selectedTask = controls.index.tasks.find((task) => task.number === controls.selected);
  const selectedPhase = data.phases.find((phase) => phase.steps.some((step) => step.number === controls.selected));
  const selectedStep = selectedPhase?.steps.find((step) => step.number === controls.selected);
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
        {selectedPhase && selectedStep && renderStepDraft && (
          <div className="studio-grid draft-layout">{renderStepDraft(selectedPhase, selectedStep)}</div>
        )}
      </div>
    </>
  );
}
