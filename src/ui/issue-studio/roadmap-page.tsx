/** @file Select a numbered task and prepare a copy-only session brief. */
import {Option} from 'effect';
import {TaskActions} from '../gist/task-actions';
import type {Portfolio} from '../gist/unlocks';
import type {Category} from '../gist/navigation';
import {Document, decodeExport, usePicker} from '../gist/sources';
import {useMemo, useState} from 'react';
import type {Session} from '../../contracts';
import type {Data} from '../gist/format';
import {links} from '../gist/model';
import {sampleLinks, samples} from '../gist/samples';
import {Workspace, type PageState} from '../gist/workspace';
import {stepPrompt} from '../gist/step-prompt';
import type {Catalogue} from '../../studio-contracts';
import {useRead} from '../use-studio-read';
import type {CommandParent} from './command-parents';
import {outline} from './roadmap';
import {Draft, SourceMarkdown, type SavedDraft} from './roadmap-draft';
import {StepDraft} from './step-draft';
import {MarkdownOutline, type FallbackMemory} from './roadmap-outline';

export interface Props {
  portfolio?: Portfolio;
  states?: ReadonlyMap<string, Category | undefined>;
  anchor?: string;
  visit?: (number: string, previous: string) => void;
  replaceAddressForLeave?: (previous: string) => void;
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
/** Check both identities before exposing the document. */
function scopedDocument({isDemo, workspace, repository}: Props, data: typeof Document.Type | undefined) {
  const sample = samples.get(repository);
  if (isDemo && sample)
    return {documents: [], markdown: '', path: sample.path, freshness: 'Demo', oid: sample.digest, export: sample.data};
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
    scroll: 0,
    expandedSteps: new Map<string, boolean>()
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
/** Show bundled links for a Demo sample and observed sessions otherwise. */
function taskLinks({isDemo, parents, repository}: Props, data: Data) {
  return (isDemo && sampleLinks(repository)) || links(parents, data);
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
        revision: sourceRevision(document),
        markdown: document.markdown
      }}
    >
      <Workspace
        key={key}
        scope={context}
        {...{data, source, memory}}
        path={document.path}
        sessions={taskLinks(context, data)}
        renderDraft={(task) => (
          <Draft
            suggestions={document.documents}
            key={task.anchor}
            drafts={memory.drafts}
            task={{...task, ...sources.get(task.anchor), requires: task.requires}}
            context={context}
            path={document.path}
          />
        )}
        renderStepDraft={(phase, step) => {
          const facts = stepPrompt({phase, step, markdown: document.markdown, path: document.path});
          if (!facts) return <p role="alert">Complete step source unavailable for this revision.</p>;
          return (
            <StepDraft
              key={step.number}
              repository={context.repository}
              workspace={context.workspace}
              step={facts}
              drafts={memory.drafts}
              suggestions={document.documents}
            />
          );
        }}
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
      <MarkdownOutline
        key={key}
        {...{context, picker, notice}}
        documents={document.documents}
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
      {document.markdown && <SourceMarkdown label="Source Markdown" markdown={document.markdown} />}
    </>
  );
}

/** Use the verified commit for a stable GitHub line link. */
function sourceRevision(doc: NonNullable<ReturnType<typeof scopedDocument>>) {
  if ('commitOid' in doc && doc.commitOid.match(/^[0-9a-f]{40}$/)) return doc.commitOid;
  return 'HEAD';
}
