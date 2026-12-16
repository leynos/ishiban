/** @file Select a numbered task and prepare a copy-only session brief. */
import {Option, Schema as S} from 'effect';
import {useChoice} from '../gist/preferences';
import {TaskActions} from '../gist/task-actions';
import type {Category} from '../gist/navigation';

import {Document, decodeExport, usePicker} from '../gist/sources';
import {useEffect, useMemo, useState} from 'react';
import type {Session} from '../../contracts';
import {links, samples, type Data} from '../gist/model';
import {Workspace, type PageState} from '../gist/workspace';
import type {Catalogue} from '../../studio-contracts';
import {useRead} from '../use-studio-read';
import type {CommandParent} from './command-parents';
import {outline} from './roadmap';
import {Draft, type SavedDraft} from './roadmap-draft';

export interface Props {
  states?: ReadonlyMap<string, Category | undefined>;
  anchor?: string;
  visit?: (number: string, previous: string) => void;
  workspaceSlug?: string;
  repository: string;
  workspace: string;
  isDemo: boolean;
  refresh: boolean;
  notice: string;
  catalogue: Catalogue | undefined;
  /** Every active session in the repository, for task activity. */
  parents: readonly Session[];
  /** The narrower set whose upstream identity a Lody command may name. */
  commandParents: readonly CommandParent[];
  options: string[];
  cachedProgress?: ReadonlyMap<string, string>;
  setChoice: (name: string) => void;
  pages?: Map<string, PageState>;
  fallbackPages?: Map<string, FallbackMemory>;
}
export interface FallbackMemory {
  selectedIndex: number | null;
  drafts: Map<string, SavedDraft>;
}
/** Show the source even when the document has no recognized checkboxes. */
function Tasks({
  context,
  markdown,
  path,
  memory,
  picker,
  notice
}: {
  picker: React.ReactNode;
  notice: string;
  context: Props;
  markdown: string;
  path: string;
  memory: FallbackMemory;
}) {
  const tasks = useMemo(() => outline(markdown), [markdown]);
  const [query, setQuery] = useState('');
  const [open, setOpen, showOpen] = useChoice(context, 'openOnly', S.Boolean, true);
  const [selectedIndex, select] = useState(() => {
    const linked = tasks.findIndex((task) => task.anchor === context.anchor);
    if (linked !== -1) return linked;
    if (memory.selectedIndex !== null) return memory.selectedIndex;
    const firstOpen = tasks.findIndex((task) => !task.done);
    return Math.max(0, firstOpen);
  });
  useEffect(() => {
    if (!context.anchor) return;
    const linked = tasks.findIndex((task) => task.anchor === context.anchor);
    if (linked === -1) return;
    memory.selectedIndex = linked;
    select(linked);
    if (tasks[linked]?.done) showOpen(false);
    setQuery('');
  }, [context.anchor, tasks, memory]);
  const remaining = tasks.filter((t) => !t.done).length;
  const visible = tasks.filter(
    (t) => (!open || !t.done) && [t.anchor, t.title, t.section].join(' ').toLowerCase().includes(query.toLowerCase())
  );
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
            <label>
              Progress · {tasks.length - remaining} of {tasks.length} complete
              <progress
                className="progress progress-primary"
                value={tasks.length - remaining}
                max={Math.max(1, tasks.length)}
              />
            </label>
            <input
              type="search"
              aria-label="Find task"
              placeholder="Find a task or section"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <label>
              <input type="checkbox" checked={open} onChange={(e) => setOpen(e.target.checked)} /> Open only
            </label>
            <div className="ledger-list">
              {visible.slice(0, 500).map((task) => (
                <div className="ledger-row" key={tasks.indexOf(task)}>
                  <button
                    type="button"
                    aria-pressed={current === task}
                    onClick={() => {
                      const index = tasks.indexOf(task);
                      context.visit?.(task.anchor, current?.anchor ?? '');
                      memory.selectedIndex = index;
                      select(index);
                    }}
                  >
                    <small>{task.section}</small>
                    {task.done ? '✓ ' : ''}
                    {task.anchor} {task.title}
                  </button>
                </div>
              ))}
              {visible.length === 0 && <p>No matching numbered tasks. Check the source below.</p>}
              {visible.length > 500 && <p>First 500 matches shown. Narrow the search.</p>}
            </div>
            <details>
              <summary>
                Source · <code>{path}</code>
              </summary>
              <pre>{markdown}</pre>
            </details>
          </div>
        </section>
        <aside className="studio-inspector">
          <div className="pane-bar">Anchor inspector</div>
          <div className="pane-scroll markdown-outline">
            {current && (
              <>
                <h2>{current.section}</h2>
                <pre>{current.lines.join('\n')}</pre>
                <a className="gist-btn" href="#roadmap-draft">
                  Draft prompt ↓
                </a>
              </>
            )}
          </div>
        </aside>
      </div>
      <div id="roadmap-draft" className="issue-studio">
        <div className="studio-grid draft-layout">
          {current && (
            <Draft
              key={selectedIndex}
              context={context}
              task={current}
              path={path}
              drafts={memory.drafts}
              draftKey={String(selectedIndex)}
            />
          )}
        </div>
      </div>
    </>
  );
}
/** Check both identities before exposing the document. */
function scopedDocument({isDemo, workspace, repository}: Props, data: typeof Document.Type | undefined) {
  const sample = samples.get(repository);
  if (isDemo && sample)
    return {markdown: '', path: sample.path, freshness: 'Demo', oid: sample.digest, export: sample.data};
  if (data?.workspaceId !== workspace) return;
  if (data.repository === repository) return data;
  return;
}
/** Disable all reads until the workspace confirms access. */
function useDocument({repository, isDemo, refresh}: Props) {
  const url = `/api/v1/studio/roadmap?repo=${encodeURIComponent(repository)}${refresh ? '&refresh=1' : ''}`;
  const disabled = isDemo || !repository;
  return useRead(disabled ? '' : url, Document);
}
/** Restore drafts and the selected task only for the original blob. */
function memoryFor(pages: Map<string, PageState>, key: string, data: Data, isDemo: boolean) {
  const prior = pages.get(key);
  if (prior) return prior;
  const tasks = data.phases.flatMap((p) => p.steps.flatMap((s) => s.tasks));
  const initial =
    tasks.find((t) => isDemo && t.number === '6.1.2') ?? tasks.find((t) => t.state === 'open') ?? tasks[0];
  const page = {
    selected: initial?.number ?? '',
    drafts: new Map<string, SavedDraft>(),
    scroll: 0
  };
  pages.set(key, page);
  return page;
}
/** Scope selections and drafts to one format, workspace, mode, repository, path and source blob. */
function documentKey(format: 'structured' | 'markdown', context: Props, source: {path: string; oid: string}) {
  const {workspace, isDemo, repository} = context;
  return JSON.stringify([format, workspace, isDemo, repository, source.path, source.oid]);
}
/** Restore fallback drafts only for the same document key. */
function fallbackMemory(pages: Map<string, FallbackMemory>, key: string): FallbackMemory {
  const prior = pages.get(key);
  if (prior) return prior;
  const memory = {selectedIndex: null, drafts: new Map<string, SavedDraft>()};
  pages.set(key, memory);
  return memory;
}
/** Retain the source prose that is absent from exported task summaries. */
function sourceTasks(markdown = '') {
  return new Map(outline(markdown).map((task) => [task.anchor, task]));
}
/** Use memory owned by the page when supplied, so drafts survive a data refresh. */
function usePages(context: Props) {
  const [localPages] = useState(() => new Map<string, PageState>());
  const [localFallbackPages] = useState(() => new Map<string, FallbackMemory>());
  return {pages: context.pages ?? localPages, fallbackPages: context.fallbackPages ?? localFallbackPages};
}
/**
 * Join only matching workspace and repository frames.
 * @param context Workspace and selectable repository list.
 * @returns The structured roadmap or the raw Markdown fallback.
 */
export function Roadmap(context: Props) {
  const frame = useDocument(context);
  const document = scopedDocument(context, frame?.data);
  const data = useMemo(() => Option.getOrUndefined(decodeExport(document?.export)), [document?.export]);
  const {pages, fallbackPages} = usePages(context);
  const picker = usePicker(context, data);
  const markdown = document?.markdown;
  const sources = useMemo(() => sourceTasks(markdown), [markdown]);
  if (!document || !data)
    return <Fallback {...{context, picker, document, fallbackPages}} loading={!frame && !!context.repository} />;
  const key = documentKey('structured', context, document);
  const memory = memoryFor(pages, key, data, context.isDemo);
  const source = <SourceInfo picker={picker} document={document} version={data.format_version} />;
  return (
    <TaskActions
      key={key}
      source={{
        scope: context,
        tasks: sources,
        path: document.path,
        revision: sourceRevision(document)
      }}
    >
      <Workspace
        key={key}
        scope={context}
        {...{data, source, memory}}
        path={document.path}
        sessions={links(context.parents, context.isDemo ? context.repository : '', data)}
        renderDraft={(task) => (
          <Draft
            key={task.anchor}
            drafts={memory.drafts}
            task={{...task, ...sources.get(task.anchor), requires: task.requires}}
            context={context}
            path={document.path}
          />
        )}
      />
    </TaskActions>
  );
}
/** Preserve the outline when Mapsplice is missing or the source fails its grammar. */
function Fallback({
  context,
  picker,
  document,
  fallbackPages,
  loading
}: {
  context: Props;
  picker: React.ReactNode;
  document: ReturnType<typeof scopedDocument>;
  fallbackPages: Map<string, FallbackMemory>;
  loading: boolean;
}) {
  const status = loading ? 'Loading roadmap…' : 'Roadmap unavailable';
  const key = document ? documentKey('markdown', context, document) : '';
  const notice = `${context.notice} · ${document ? 'Mapsplice export unavailable · Markdown outline' : status}`;
  if (document)
    return (
      <Tasks
        key={key}
        {...{context, picker, notice}}
        markdown={document.markdown}
        path={document.path}
        memory={fallbackMemory(fallbackPages, key)}
      />
    );
  return (
    <div className="studio-shell">
      <aside className="studio-rail">
        <div className="pane-bar">Roadmap catalogue</div>
        <div className="rail-controls">
          <div className="progress-track" />
          {picker}
        </div>
      </aside>
      <section className="studio-main">
        <p className="pane-bar" role="status">
          {notice}
        </p>
      </section>
      <aside className="studio-inspector" />
    </div>
  );
}

/** Pair the source revision and original text with the current picker. */
function SourceInfo({
  picker,
  document,
  version
}: {
  picker: React.ReactNode;
  document: NonNullable<ReturnType<typeof scopedDocument>>;
  version: Data['format_version'];
}) {
  return (
    <>
      {picker}
      <div className="sync-card" role="status">
        <b>
          ✓ {document.freshness} · format_version {version}
        </b>
        <code>
          {document.path} · {document.oid.slice(0, 12)}
        </code>
      </div>
      {document.markdown && (
        <details>
          <summary>Source Markdown</summary>
          <pre className="json-pre">{document.markdown}</pre>
        </details>
      )}
    </>
  );
}

/** Use the verified commit for a stable GitHub line link. */
function sourceRevision(doc: NonNullable<ReturnType<typeof scopedDocument>>) {
  if ('commitOid' in doc && doc.commitOid.match(/^[0-9a-f]{40}$/)) return doc.commitOid;
  return 'HEAD';
}
