/** @file Keep a workspace-scoped progress index of visited or explicitly checked repositories. */
import {Option, Schema as S} from 'effect';
import {useEffect, useState} from 'react';
import {readStudio} from '../../studio-contracts';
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
  setChoice: (name: string) => void;
}
/** A failed project leaves other progress rows usable. */
async function check(name: string, workspace: string, signal: AbortSignal) {
  try {
    const frame = await readStudio(`/api/v1/studio/roadmap?repo=${encodeURIComponent(name)}`, Document, signal);
    if (frame.workspaceId !== workspace || frame.repository !== name) return 'Unavailable';
    const data = Option.getOrUndefined(decodeExport(frame.export));
    return data ? summary(data) : 'Markdown only';
  } catch {
    return 'Unavailable';
  }
}
/** Check every linked repository in the background, one read at a time, and report progress. */
function useBackgroundScan(context: Scope, seen: Map<string, string>, save: (name: string, value: string) => void) {
  // Serial reads keep the GitHub installation and the worker's Mapsplice lock
  // unhurried; leaving the page or switching workspace aborts the read in flight.
  const {workspace, repository, options, isDemo} = context;
  const pending = isDemo ? [] : options.filter((n) => !seen.has(n) && n !== repository);
  const name = pending[0];
  useEffect(() => {
    if (!name) return;
    const controller = new AbortController();
    void check(name, workspace, controller.signal).then((result) => {
      if (!controller.signal.aborted) save(name, result);
    });
    return () => controller.abort();
  }, [name, workspace, save]);
  if (!name) return null;
  const total = options.filter((n) => n !== repository).length;
  return (
    <p className="eyebrow">
      Checking {total - pending.length + 1} of {total} repositories
    </p>
  );
}
/**
 * Track completed and total tasks for each opened roadmap in this workspace.
 * @param context Workspace and linked repositories.
 * @param data Current verified document, when available.
 * @param hasMarkdown Whether the current repository loaded usable Markdown without an export.
 * @returns The catalogue controls, including a bounded progress scan.
 */
export function usePicker(context: Scope, data: Data | undefined, hasMarkdown = false) {
  const [seen, update] = useState(() => new Map<string, string>());
  const [save] = useState(() => (name: string, value: string) => update((old) => new Map(old).set(name, value)));
  const {repository, isDemo} = context;
  useEffect(() => {
    if (data) save(repository, summary(data));
    else if (hasMarkdown) save(repository, 'Markdown only');
  }, [repository, data, hasMarkdown, save]);
  const counts = isDemo ? demoCounts : seen;
  const scanStatus = useBackgroundScan(context, counts, save);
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
        {scanStatus}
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
