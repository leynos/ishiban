/** @file Select a numbered task and prepare a copy-only session brief. */
import {Schema as S} from 'effect';
import {useMemo, useState} from 'react';
import type {Catalogue} from '../../studio-contracts';
import {useRead} from '../use-studio-read';
import type {CommandParent} from './command-parents';
import {useParent} from './composer-memory';
import {CopyButton, DispatchBuilder} from './dispatch-builder';
import {outline, type Task} from './roadmap';

const Document = S.Struct({
  repository: S.String,
  workspaceId: S.String,
  path: S.String,
  oid: S.String,
  markdown: S.String,
  freshness: S.String
});
const example = `## 1. Reliable imports
### 1.1 Verify the input
- [x] 1.1.1 Define the file format
- [ ] 1.1.2 Validate column names
  - Requires: 1.1.1
  - Success: identify missing columns before importing rows.
### 1.2 Recover from interruptions
- [ ] 1.2.1 Resume a partial import
  - Requires: 1.1.2`;
interface Props {
  repository: string;
  workspace: string;
  isDemo: boolean;
  refresh: boolean;
  notice: string;
  catalogue: Catalogue | undefined;
  parents: readonly CommandParent[];
}
/** Assemble a prompt from the actual task block, preserving acceptance criteria. */
function Draft({context, task, path}: {context: Props; task: Task; path: string}) {
  const [recipe, setRecipe] = useState('Implement');
  const [edited, setEdited] = useState<string | null>(null);
  const {repository, workspace, catalogue, parents} = context;
  const {parent, setParent} = useParent(parents);
  const title = `(${task.anchor}) ${task.title}`;
  const branch = `roadmap-${task.anchor}-${
    task.title
      .toLowerCase()
      .replaceAll(/[^a-z0-9]+/g, '-')
      .slice(0, 48)
      .replace(/-+$/, '') || 'task'
  }`;
  const prompt =
    edited ??
    [
      `${recipe} roadmap task ${task.anchor} in ${repository}.`,
      path,
      task.section,
      task.lines.join('\n').trim(),
      'Check prerequisites and repository guidance. Report verification evidence and outstanding risks.'
    ].join('\n\n');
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
        <label>
          Template
          <select disabled={edited !== null} value={recipe} onChange={(e) => setRecipe(e.target.value)}>
            <option>Implement</option>
            <option>Write an ExecPlan for</option>
            <option>Review the implementation of</option>
          </select>
        </label>
        <textarea aria-label="Roadmap prompt" value={prompt} onChange={(e) => setEdited(e.target.value)} />
        <button className="btn btn-sm mr-2" type="button" onClick={() => setEdited(null)}>
          Reset template
        </button>
        <CopyButton label="Copy prompt" text={prompt} />
      </section>
      <DispatchBuilder
        {...{repository, workspace, catalogue, parents, parent, setParent, prompt}}
        initialBranch={branch}
        initialTitle={title}
      />
    </>
  );
}
/** Show the source even when the document has no recognized checkboxes. */
function Tasks({context, markdown, path}: {context: Props; markdown: string; path: string}) {
  const tasks = useMemo(() => outline(markdown), [markdown]);
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(true);
  const [selected, select] = useState(() => tasks.find((t) => !t.done) ?? tasks[0]);
  const remaining = tasks.filter((t) => !t.done).length;
  const visible = tasks.filter(
    (t) => (!open || !t.done) && [t.anchor, t.title, t.section].join(' ').toLowerCase().includes(query.toLowerCase())
  );
  const current = selected;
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
              <button type="button" aria-pressed={current === task} onClick={() => select(task)}>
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
      {current && <Draft key={tasks.indexOf(current)} context={context} task={current} path={path} />}
    </div>
  );
}
/** Check both identities before exposing the document. */
function scopedDocument({isDemo, workspace, repository}: Props, data: typeof Document.Type | undefined) {
  if (isDemo) return {markdown: example, path: 'docs/roadmap.md', freshness: 'Demo'};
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
/**
 * Read only the selected repository and suppress foreign workspace frames.
 * @param context Current repository and workspace resources.
 * @returns A task outline and draft when available.
 */
export function Roadmap(context: Props) {
  const {repository, notice} = context;
  const frame = useDocument(context);
  const unavailable = !!frame || !repository;
  const placeholder = unavailable ? 'Roadmap unavailable' : 'Loading roadmap…';
  const data = frame?.data;
  const document = scopedDocument(context, data);
  return (
    <>
      <p className="studio-status" role="status">
        {notice} · {document?.freshness ?? placeholder} · Markdown outline
      </p>
      {document && <Tasks context={context} markdown={document.markdown} path={document.path} />}
    </>
  );
}
