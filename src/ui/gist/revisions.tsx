/** @file Keep dependency revision choices independent across projects and shared across views. */
import {useChoice} from './preferences';
import {Schema as S} from 'effect';
import {useEffect, useState, type Dispatch, type SetStateAction} from 'react';
import {useRead} from '../use-studio-read';
import {ExportSchema, type Data} from './format';
import {indexRoadmap} from './model';
import type {Snapshot} from './external';
import {binding, matchesFrame} from './revision-rules';

const Frame = S.Struct({
  workspaceId: S.String,
  repository: S.String,
  revision: S.Literals(['main', 'release']),
  refName: S.String.check(S.isPattern(/\S/)),
  commitOid: S.String.check(S.isPattern(/^[0-9a-f]{40}$/)),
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
type Sources = Map<string, Snapshot>;
interface Request {
  project: string;
  repository: string;
  revision: string;
  workspace: string;
  url: string;
  publish: Dispatch<SetStateAction<Sources>>;
}

/** Isolate cancellation and errors so switching one project preserves its siblings. */
function Revision({request}: {request: Request}) {
  const {url, repository, publish} = request;
  const key = JSON.stringify([request.project, url]);
  const frame = useRead(url, Frame);
  const doc = frame?.data;
  const valid = matchesFrame(doc, request);
  useEffect(() => {
    if (!valid || !doc) return;
    const {items, groups} = indexRoadmap(doc.export, new Map());
    publish((previous) => new Map(previous).set(key, {items, groups}));
    return () =>
      publish((previous) => {
        const next = new Map(previous);
        next.delete(key);
        return next;
      });
  }, [publish, key, doc, valid]);
  if (!repository) return <span>Missing or ambiguous linked repository</span>;
  if (!valid || !doc) return <span role="status">{frame ? 'Roadmap unavailable' : 'Checking…'}</span>;
  return (
    <a href={`https://github.com/${repository}/blob/${doc.commitOid}/${doc.path}`}>
      {repository} · {doc.refName} · {doc.commitOid.slice(0, 8)}
    </a>
  );
}

/** Choose the upstream revision that one project's prerequisites are checked against. */
function RevisionPicker({request, choose}: {request: Request; choose: (revision: string) => void}) {
  return (
    <div className="revision-picker">
      <label>
        {request.project} revision{' '}
        <select
          value={request.revision}
          disabled={!request.repository}
          onChange={(event) => choose(event.target.value)}
        >
          <option value="main">main HEAD</option>
          <option value="release">Latest release</option>
        </select>
      </label>
      <Revision key={request.url} request={request} />
    </div>
  );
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

/** Collect direct project names only. Upstream documents never initiate further reads.
 * @param data Local export.
 * @param scope Current workspace access.
 * @returns Pickers and validated snapshots.
 */
export function useRevisions(data: Data, scope?: Scope) {
  const [releases, setReleases] = useChoice(scope, `releases:${scope?.repository}`, S.Array(S.String), []);
  const [sources, publish] = useState<Sources>(new Map());
  const workspace = scope?.workspace ?? '';
  const external: Sources = new Map();
  const pickers = externalProjects(data).map((project) => {
    const repository = binding(project, scope);
    const revision = releases.includes(repository) ? 'release' : 'main';
    const url = revisionUrl(repository, revision, scope);
    const source = sources.get(JSON.stringify([project, url]));
    if (source) external.set(project, source);
    const others = releases.filter((name) => name !== repository);
    return (
      <RevisionPicker
        key={project}
        request={{project, repository, workspace, url, revision, publish}}
        choose={(next) => setReleases(next === 'release' ? [...others, repository] : others)}
      />
    );
  });
  return {external, pickers, releases};
}
