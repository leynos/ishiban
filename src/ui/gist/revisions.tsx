/** @file Keep dependency revision choices independent across projects and shared across views. */
import {useChoice} from './preferences';
import {Schema as S} from 'effect';
import {useEffect, useState, type Dispatch, type SetStateAction} from 'react';
import {useRead} from '../use-studio-read';
import {ExportSchema, indexRoadmap, type Data} from './model';
import type {Snapshot} from './external';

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

/** Ignore case and common repository name separators. */
const normalize = (name: string) => name.toLowerCase().replaceAll(/[-_.]/g, '');
/** Reject responses from a previous selection before computing completion. */
function matchesFrame(doc: typeof Frame.Type | undefined, {workspace, repository, revision}: Request) {
  return (
    doc?.workspaceId === workspace &&
    doc.repository === repository &&
    doc.revision === revision &&
    (revision === 'release' || doc.refName === 'main')
  );
}
/** Accept OrthoConfig for ortho-config only when the linked name is unique.
 * @param project Name in the roadmap.
 * @param scope Linked repositories for this workspace.
 * @returns Unique repository or an empty string.
 */
export function binding(project: string, scope?: Scope) {
  if (!scope || scope.isDemo) return '';
  const matches = scope.options.filter(
    (name) => name !== scope.repository && normalize(name.split('/')[1] ?? '') === normalize(project)
  );
  return matches.length === 1 ? (matches[0] ?? '') : '';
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
    const {tasks, groups} = indexRoadmap(doc.export, new Map());
    publish((previous) => new Map(previous).set(key, {tasks, groups}));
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

/** Collect direct project names only. Upstream documents never initiate further reads.
 * @param data Local export.
 * @param scope Current workspace access.
 * @returns Pickers and validated snapshots.
 */
export function useRevisions(data: Data, scope?: Scope) {
  const [releases, choose] = useChoice(scope, `releases:${scope?.repository}`, S.Array(S.String), []);
  const [sources, publish] = useState<Sources>(new Map());
  const projects = new Set(
    data.phases.flatMap((p) =>
      p.steps.flatMap((s) => s.tasks.flatMap((t) => t.external_requires?.map((r) => r.project) ?? []))
    )
  );
  const external: Sources = new Map();
  const refresh = scope?.refresh ? '&refresh=1' : '';
  const pickers = [...projects].map((project) => {
    const repository = binding(project, scope);
    const revision = releases.includes(repository) ? 'release' : 'main';
    const workspace = scope?.workspace ?? '';
    const url = repository
      ? `/api/v1/studio/roadmap?repo=${encodeURIComponent(repository)}&revision=${revision}${refresh}`
      : '';
    const source = sources.get(JSON.stringify([project, url]));
    if (source) external.set(project, source);
    return (
      <div className="revision-picker" key={project}>
        <label>
          {project} revision{' '}
          <select
            value={revision}
            disabled={!repository}
            onChange={(event) =>
              choose(
                event.target.value === 'release'
                  ? [...releases, repository]
                  : releases.filter((name) => name !== repository)
              )
            }
          >
            <option value="main">main HEAD</option>
            <option value="release">Latest release</option>
          </select>
        </label>
        <Revision key={url} request={{project, repository, workspace, url, revision, publish}} />
      </div>
    );
  });
  return {external, pickers};
}
