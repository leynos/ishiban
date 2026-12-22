/** @file Select a numbered task and prepare a copy-only session brief. */
import {Option} from 'effect';
import {Document, decodeExport, usePicker} from '../gist/sources';
import {useMemo, useState} from 'react';
import type {Session} from '../../contracts';
import {links, samples, type Data} from '../gist/model';
import {Workspace, type PageState} from '../gist/workspace';
import type {Catalogue} from '../../studio-contracts';
import {useRead} from '../use-studio-read';
import type {CommandParent} from './command-parents';
import {useParent} from './composer-memory';
import {CopyButton, DispatchBuilder} from './dispatch-builder';
import {PromptBank} from './prompt-bank';
import {outline, type Task} from './roadmap';

interface Props {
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
  setChoice: (name: string) => void;
  pages?: Map<string, PageState>;
  fallbackPages?: Map<string, FallbackMemory>;
}
/** Assemble a prompt from the actual task block, preserving acceptance criteria. */
function Draft({
  context,
  task,
  path,
  drafts,
  draftKey
}: {
  context: Props;
  task: Task;
  path: string;
  drafts: Map<string, string>;
  draftKey?: string;
}) {
  const [recipe, setRecipe] = useState('Implement');
  const key = draftKey ?? task.anchor;
  const [edited, setEdited] = useState<string | null>(drafts.get(key) ?? null);
  const {repository, workspace, catalogue, commandParents} = context;
  const {parent, setParent} = useParent(commandParents);
  const title = `(${task.anchor}) ${task.title}`;
  function compose(controls: React.ReactNode, result?: {prompt: string; branch: string}) {
    const prompt = edited ?? result?.prompt ?? '';
    return (
      <>
        <section>
          <h2>{title}</h2>
          <small>{task.section}</small>
          {task.requires.length > 0 && (
            <div className="mb-2">
              Requires <code>{task.requires.join(', ')}</code>
            </div>
          )}
          {controls}
          {result && (
            <>
              <textarea
                aria-label="Roadmap prompt"
                value={prompt}
                onChange={(e) => {
                  drafts.set(key, e.target.value);
                  setEdited(e.target.value);
                }}
              />
              <button
                className="btn btn-sm mr-2"
                type="button"
                onClick={() => {
                  drafts.delete(key);
                  setEdited(null);
                }}
              >
                Reset template
              </button>
              <CopyButton label="Copy prompt" text={prompt} />
            </>
          )}
        </section>
        <DispatchBuilder
          {...{repository, workspace, catalogue, prompt}}
          parents={commandParents}
          parent={parent}
          setParent={setParent}
          initialBranch={result?.branch ?? ''}
          initialTitle={title}
        />
      </>
    );
  }
  if (!context.isDemo)
    return (
      <PromptBank {...{repository, workspace, task, path}} locked={edited !== null}>
        {compose}
      </PromptBank>
    );
  const branch = `roadmap-${task.anchor}-${
    task.title
      .toLowerCase()
      .replaceAll(/[^a-z0-9]+/g, '-')
      .slice(0, 48)
      .replace(/-+$/, '') || 'task'
  }`;
  const prompt = [
    `${recipe} roadmap task ${task.anchor} in ${repository}.`,
    path,
    task.section,
    task.lines.join('\n').trim(),
    'Check prerequisites and repository guidance. Report verification evidence and outstanding risks.'
  ].join('\n\n');
  return compose(
    <label>
      Template
      <select disabled={edited !== null} value={recipe} onChange={(e) => setRecipe(e.target.value)}>
        <option>Implement</option>
        <option>Write an ExecPlan for</option>
        <option>Review the implementation of</option>
      </select>
    </label>,
    {branch, prompt}
  );
}
export interface FallbackMemory {
  selectedIndex: number | null;
  drafts: Map<string, string>;
}
/** Show the source even when the document has no recognized checkboxes. */
function Tasks({
  context,
  markdown,
  path,
  memory
}: {
  context: Props;
  markdown: string;
  path: string;
  memory: FallbackMemory;
}) {
  const tasks = useMemo(() => outline(markdown), [markdown]);
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(true);
  const [selectedIndex, select] = useState(() => {
    if (memory.selectedIndex !== null) return memory.selectedIndex;
    const firstOpen = tasks.findIndex((task) => !task.done);
    return Math.max(0, firstOpen);
  });
  const remaining = tasks.filter((t) => !t.done).length;
  const visible = tasks.filter(
    (t) => (!open || !t.done) && [t.anchor, t.title, t.section].join(' ').toLowerCase().includes(query.toLowerCase())
  );
  const current = tasks[selectedIndex];
  return (
    <div className="studio-grid">
      <section>
        <h2>Roadmap tasks</h2>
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
      </section>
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
    drafts: new Map<string, string>(),
    scroll: 0
  };
  pages.set(key, page);
  return page;
}
/** Scope fallback drafts to one workspace, mode, repository, path and source blob. */
function fallbackMemory(pages: Map<string, FallbackMemory>, key: string): FallbackMemory {
  const prior = pages.get(key);
  if (prior) return prior;
  const memory = {selectedIndex: null, drafts: new Map<string, string>()};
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
  const picker = usePicker(context, data, Boolean(document));
  const markdown = document?.markdown;
  const sources = useMemo(() => sourceTasks(markdown), [markdown]);
  if (!document || !data)
    return <Fallback {...{context, picker, document, fallbackPages}} loading={!frame && !!context.repository} />;
  const key = `${context.repository}:${document.oid}`;
  const memory = memoryFor(pages, key, data, context.isDemo);
  const source = <SourceInfo picker={picker} document={document} />;
  return (
    <Workspace
      key={key}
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
  const key = document
    ? JSON.stringify(['markdown', context.workspace, context.isDemo, context.repository, document.path, document.oid])
    : '';
  return (
    <div className="issue-studio">
      <div className="max-w-md">{picker}</div>
      <p className="studio-status" role="status">
        {context.notice} · {document ? 'Mapsplice export unavailable · Markdown outline' : status}
      </p>
      {document && (
        <Tasks
          key={key}
          context={context}
          markdown={document.markdown}
          path={document.path}
          memory={fallbackMemory(fallbackPages, key)}
        />
      )}
    </div>
  );
}

/** Pair the source revision and original text with the current picker. */
function SourceInfo({
  picker,
  document
}: {
  picker: React.ReactNode;
  document: NonNullable<ReturnType<typeof scopedDocument>>;
}) {
  return (
    <>
      {picker}
      <div className="sync-card" role="status">
        <b>✓ {document.freshness} · format_version 2</b>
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
