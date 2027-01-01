/** @file Keep dependency revision choices independent across projects and shared across views. */
import {useChoice} from './preferences';
import {Schema as S} from 'effect';
import {useEffect, useMemo, useRef, useState} from 'react';
import {readStudio} from '../../studio-contracts';
import {ExportSchema, type Data} from './format';
import {indexRoadmap} from './model';
import type {Snapshot} from './external';
import {binding, matchesFrame} from './revision-rules';

const Frame = S.Struct({
  workspaceId: S.String,
  repository: S.String,
  revision: S.Literals(['main', 'release']),
  refName: S.String.check(S.isPattern(/\S/)),
  commitOid: S.String.check(S.isPattern(/^[0-9a-f]{40}(?:[0-9a-f]{24})?$/)),
  path: S.Literals(['docs/roadmap.md', 'roadmap.md']),
  export: ExportSchema
});
export interface Scope {
  workspace: string;
  repository: string;
  options: string[];
  isDemo: boolean;
  refresh: boolean;
}
type Document = typeof Frame.Type;
type Results = ReadonlyMap<string, Document | null>;
interface Request {
  project: string;
  repository: string;
  workspace: string;
  revision: string;
  url: string;
  key: string;
}

/** Name each upstream project that a task requires. */
function externalProjects(data: Data): string[] {
  const tasks = data.phases.flatMap((phase) => phase.steps.flatMap((step) => step.tasks));
  const requirements = tasks.flatMap((task) => task.external_requires ?? []);
  return [...new Set(requirements.map((requirement) => requirement.project))];
}

/** Address one linked roadmap, or nothing when the project has no unique repository. */
function revisionUrl(repository: string, revision: string, scope?: Scope): string {
  if (!repository) return '';
  const refresh = scope?.refresh ? '&refresh=1' : '';
  return `/api/v1/studio/roadmap?repo=${encodeURIComponent(repository)}&revision=${revision}${refresh}`;
}

/** Only direct prerequisites can initiate reads. A demo or ambiguous binding has no URL. */
function requestsFor(data: Data, choices: readonly string[], scope?: Scope): Request[] {
  return externalProjects(data).map((project) => {
    const repository = binding(project, scope);
    const revision = choices.includes(repository) ? 'release' : 'main';
    const workspace = scope?.workspace ?? '';
    const url = revisionUrl(repository, revision, scope);
    return {project, revision, repository, workspace, url, key: JSON.stringify([project, url])};
  });
}

/** Cancel before dropping a result so a late response cannot repopulate it. */
function retire(reads: Map<string, AbortController>, requests: Request[]) {
  const wanted = new Set(requests.map((request) => request.key));
  const obsolete = [...reads.keys()].filter((key) => !wanted.has(key));
  for (const key of obsolete) {
    reads.get(key)?.abort();
    reads.delete(key);
  }
  return obsolete;
}

/** Retire only changed selections so slow siblings keep their original read. */
function useResults(requests: Request[]) {
  const [results, setResults] = useState<Results>(new Map());
  const active = useRef(new Map<string, AbortController>());
  useEffect(() => {
    const reads = active.current;
    return () => {
      for (const control of reads.values()) control.abort();
      reads.clear();
    };
  }, []);
  useEffect(() => {
    const reads = active.current;
    const obsolete = retire(reads, requests);
    if (obsolete.length > 0)
      setResults((previous) => {
        const next = new Map(previous);
        for (const key of obsolete) next.delete(key);
        return next;
      });
    for (const {key, url} of requests) {
      if (!url || reads.has(key)) continue;
      const control = new AbortController();
      reads.set(key, control);
      void readStudio(url, Frame, control.signal)
        .catch(() => null)
        .then((doc) => {
          if (!control.signal.aborted) setResults((previous) => new Map(previous).set(key, doc));
        });
    }
  }, [requests]);
  return results;
}

/**
 * Derive both the displayed provenance and dependency evidence from the same selection.
 * @param requests Current selections, for example a project's main branch.
 * @param results Decoded responses keyed by project and URL.
 * @returns Only matching snapshots, with status for each picker.
 */
export function revisionState(requests: Request[], results: Results) {
  const external = new Map<string, Snapshot>();
  const rows = requests.map((request) => {
    const result = results.get(request.key);
    const frame = result ?? undefined;
    const doc = matchesFrame(frame, request) ? frame : undefined;
    if (doc) {
      const {items, groups} = indexRoadmap(doc.export, new Map());
      external.set(request.project, {items, groups});
    }
    return {
      project: request.project,
      repository: request.repository,
      revision: request.revision,
      doc,
      pending: result === undefined
    };
  });
  return {external, rows};
}

/**
 * Own the current selections and cancel obsolete reads.
 * @param data Local export.
 * @param scope Current workspace access.
 * @returns Validated project snapshots and revision control state.
 */
export function useRevisions(data: Data, scope?: Scope) {
  const [choices, setChoices] = useChoice(scope, `releases:${scope?.repository}`, S.Array(S.String), []);
  const requests = useMemo(() => requestsFor(data, choices, scope), [data, choices, scope]);
  const results = useResults(requests);
  const state = useMemo(() => revisionState(requests, results), [requests, results]);
  const choose = (repository: string, revision: string) =>
    setChoices(revision === 'release' ? [...choices, repository] : choices.filter((name) => name !== repository));
  return {...state, choose, releases: choices};
}

type Row = ReturnType<typeof revisionState>['rows'][number];

/** Make the selected commit inspectable even when multiple projects share a revision name. */
function Provenance({repository, doc, pending}: Row) {
  if (!repository) return <span>Missing or ambiguous linked repository</span>;
  if (!doc) return <span role="status">{pending ? 'Checking…' : 'Roadmap unavailable'}</span>;
  return (
    <a href={`https://github.com/${repository}/blob/${doc.commitOid}/${doc.path}`}>
      {repository} · {doc.refName} · {doc.commitOid.slice(0, 8)}
    </a>
  );
}

/**
 * Render one independent choice for each direct upstream project.
 * @param rows Selections and matching provenance.
 * @param choose Update the selected project revision.
 * @returns The revision controls shared across roadmap views.
 */
export function RevisionPickers({rows, choose}: Pick<ReturnType<typeof useRevisions>, 'rows' | 'choose'>) {
  return rows.map((row) => (
    <div className="revision-picker" key={row.project}>
      <label>
        {row.project} revision{' '}
        <select
          value={row.revision}
          disabled={!row.repository}
          onChange={(event) => choose(row.repository, event.target.value)}
        >
          <option value="main">main HEAD</option>
          <option value="release">Latest release</option>
        </select>
      </label>
      <Provenance {...row} />
    </div>
  ));
}
