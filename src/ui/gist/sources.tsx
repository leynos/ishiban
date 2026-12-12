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
/** Count source checkboxes independently of in-memory simulations. */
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
/** Keep an explicit batch finite and serial so it cannot flood the GitHub installation. */
function useBatch(context: Scope, seen: Map<string, string>, save: (name: string, value: string) => void) {
  const [queue, setQueue] = useState<string[]>([]);
  const name = queue[0];
  const workspace = context.workspace;
  useEffect(() => {
    if (!name) return;
    const controller = new AbortController();
    void check(name, workspace, controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      save(name, result);
      setQueue((previous) => previous.slice(1));
    });
    return () => controller.abort();
  }, [name, workspace, save]);
  const pending = context.options.filter((n) => !seen.has(n) && n !== context.repository).slice(0, 10);
  if (context.isDemo) return null;
  if (name)
    return (
      <button className="gist-btn" type="button" onClick={() => setQueue([])}>
        Stop checking · {queue.length} left
      </button>
    );
  return (
    <button className="gist-btn" type="button" disabled={pending.length === 0} onClick={() => setQueue(pending)}>
      Check next {pending.length} repositories
    </button>
  );
}
/**
 * Track completed and total tasks for each opened roadmap in this workspace.
 * @param context Workspace and linked repositories.
 * @param data Current verified document, when available.
 * @returns The catalogue controls, including a bounded progress scan.
 */
export function usePicker(context: Scope, data: Data | undefined) {
  const [seen, update] = useState(() => new Map<string, string>());
  const [save] = useState(() => (name: string, value: string) => update((old) => new Map(old).set(name, value)));
  const {repository, isDemo} = context;
  useEffect(() => {
    if (data) save(repository, summary(data));
  }, [repository, data, save]);
  const counts = isDemo ? demoCounts : seen;
  const action = useBatch(context, counts, save);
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
        {action}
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
