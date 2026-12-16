/** @file Keep a workspace-scoped progress index of visited or explicitly checked repositories. */
import {Schema as S} from 'effect';
import {useEffect, useState} from 'react';
import {ExportSchema, progress, samples, type Data} from './model';

export const Document = S.Struct({
  repository: S.String,
  workspaceId: S.String,
  path: S.Literals(['docs/roadmap.md', 'roadmap.md']),
  export: S.optional(S.Unknown),
  oid: S.String,
  markdown: S.String,
  freshness: S.String
});
export const decodeExport = S.decodeUnknownOption(ExportSchema);
/** Summarize completed tasks across all phases. */
function summary(data: Data) {
  const count = progress(data.phases.flatMap((p) => p.steps.flatMap((s) => s.tasks)));
  return `${count.done}/${count.total} · ${count.percent}%`;
}
const demoCounts = new Map(
  [...samples].map(([name, sample]) => [name, summary(S.decodeUnknownSync(ExportSchema)(sample.data))])
);
interface Scope {
  repository: string;
  workspace: string;
  isDemo: boolean;
  options: string[];
  cachedProgress?: ReadonlyMap<string, string>;
  setChoice: (name: string) => void;
}
/**
 * Track completed and total tasks for each opened roadmap in this workspace.
 * @param context Workspace and linked repositories.
 * @param data Current verified document, when available.
 * @param hasMarkdown Whether the current repository loaded usable Markdown without an export.
 * @returns The catalogue controls, including cached progress.
 */
export function usePicker(context: Scope, data: Data | undefined, hasMarkdown = false) {
  const [seen, update] = useState(() => new Map<string, string>());
  const [save] = useState(() => (name: string, value: string) => update((old) => new Map(old).set(name, value)));
  const {repository, isDemo} = context;
  useEffect(() => {
    if (data) save(repository, summary(data));
    else if (hasMarkdown) save(repository, 'Markdown only');
  }, [repository, data, hasMarkdown, save]);
  const counts = isDemo ? demoCounts : new Map([...(context.cachedProgress ?? []), ...seen]);
  return (
    <>
      <label htmlFor="gist-repository" className="eyebrow">
        Repository
      </label>
      <select
        className="field-select"
        id="gist-repository"
        value={repository}
        onChange={(e) => context.setChoice(e.target.value)}
      >
        {context.options.map((name) => (
          <option key={name} value={name}>{`${name} · ${counts.get(name) ?? 'Open roadmap'}`}</option>
        ))}
      </select>
      <details>
        <summary>Repository progress ({counts.size})</summary>
        <div className="repo-progress">
          {[...counts].map(([name, value]) => (
            <button type="button" className="step-link" key={name} onClick={() => context.setChoice(name)}>
              <span>{name}</span>
              <span>{value}</span>
            </button>
          ))}
        </div>
      </details>
    </>
  );
}
