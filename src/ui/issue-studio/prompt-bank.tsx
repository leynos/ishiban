/** @file Edit a project profile and preview an unsaved Jinja template locally. */
import {Schema as S} from 'effect';
import {useEffect, useState, type ReactNode} from 'react';
import {useRead} from '../use-studio-read';
import type {Task} from './roadmap';
import type {StepPrompt} from '../gist/step-prompt';

const identity = {workspaceId: S.String, repository: S.String};
const DocumentSource = S.Literals(['project', 'template', 'discovered']);
const Bank = S.Struct({
  ...identity,
  revision: S.String,
  templates: S.Record(S.String, S.String),
  builtins: S.Array(S.String),
  template: S.String,
  options: S.String,
  documents: S.Struct({withFiles: DocumentSource, withoutFiles: DocumentSource}),
  references: S.NullOr(S.Array(S.String))
});
const Rendered = S.Struct({...identity, prompt: S.String, branch: S.String});
const Failure = S.Struct({description: S.String});
type Settings = typeof Bank.Type;
interface Props {
  repository: string;
  workspace: string;
  task?: Task;
  step?: StepPrompt;
  path: string;
  /** Operator's branch, or empty to accept the generated one. */
  branch: string;
  locked: boolean;
  suggestions?: readonly string[] | null | undefined;
  children: (controls: ReactNode, result?: typeof Rendered.Type) => ReactNode;
}
interface PreviewTarget {
  task?: {
    number: string;
    text: string;
    block: string;
    path: string;
    checked: boolean;
    sections: NonNullable<Task['sections']>;
  };
  step?: StepPrompt;
}
/** Scope preferences by the same owner/name as the roadmap reader. */
function endpoint(repository: string) {
  return `/api/v1/roadmap-prompts?repo=${encodeURIComponent(repository)}`;
}
/** Reject stale workspace frames before displaying any settings or output. */
function verify<T extends typeof Rendered.Type | Settings>(value: T, props: Pick<Props, 'repository' | 'workspace'>) {
  if (value.repository !== props.repository || value.workspaceId !== props.workspace)
    throw new Error('Unexpected project or workspace.');
  return value;
}
/** Keep server validation feedback separate from successful render frames. */
async function request<T>(
  schema: S.Decoder<T>,
  repository: string,
  {method, signal}: {method: 'PUT' | 'POST'; signal?: AbortSignal},
  body: string
): Promise<T> {
  const response = await fetch(endpoint(repository), {
    method,
    body,
    headers: {'Content-Type': 'application/json'},
    signal: signal ?? null
  });
  const json: unknown = await response.json();
  if (!response.ok) throw new Error(S.decodeUnknownSync(Failure)(json).description);
  return S.decodeUnknownSync(schema)(json);
}
/** Report safe local errors without exposing a raw network response. */
function failureMessage(error: Error | string) {
  return error instanceof Error ? error.message : 'Preview unavailable.';
}
/** Discard an old response immediately when any preview input changes. */
function usePreview(props: Props, body: string) {
  const [state, set] = useState<{body: string; result?: typeof Rendered.Type; error?: string}>();
  const {repository, workspace} = props;
  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void request(Rendered, repository, {method: 'POST', signal: controller.signal}, body)
        .then((raw) => {
          const result = verify(raw, {repository, workspace});
          if (!controller.signal.aborted) set({body, result});
        })
        .catch((error: Error) => {
          if (!controller.signal.aborted) set({body, error: failureMessage(error)});
        });
    }, 180);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [body, repository, workspace]);
  return state?.body === body ? state : undefined;
}
/** Normalize edits only when constructing a preview or saving a profile. */
function documents(text: string) {
  return [
    ...new Set(
      text
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean)
    )
  ];
}
/** Look up the bank's decision for the files that discovery found, and show the matching list. */
function seed({documents: choices, references}: Settings, suggestions: Props['suggestions']) {
  const source = suggestions?.length ? choices.withFiles : choices.withoutFiles;
  const paths = source === 'discovered' ? suggestions : (references ?? suggestions);
  return {docs: paths?.join('\n') ?? '', inherit: source === 'template'};
}
/** Save a template independently of the project that is currently using it. */
function useEditor(props: Props, initial: Settings) {
  const [bank, setBank] = useState(initial);
  const [selected, select] = useState(bank.template);
  const [name, rename] = useState(selected);
  const [source, edit] = useState(bank.templates[selected] ?? '');
  const [options, configure] = useState(bank.options);
  const [seeded] = useState(() => seed(initial, props.suggestions));
  const [docs, remember] = useState(seeded.docs);
  const [inherit, setInherit] = useState(seeded.inherit);
  const [saving, setSaving] = useState(false);
  const [notice, report] = useState('');
  const {task, step, path, branch} = props;
  const references = inherit ? null : documents(docs);
  const target: PreviewTarget = {};
  if (task)
    target.task = {
      number: task.anchor,
      text: task.title,
      block: task.lines.join('\n'),
      path,
      checked: task.done,
      sections: task.sections ?? []
    };
  if (step) target.step = step;
  const preview = usePreview(
    props,
    JSON.stringify({
      source,
      template: selected,
      options,
      references,
      branch,
      ...target
    })
  );
  const changed = source !== bank.templates[selected] || name !== selected;
  function choose(value: string) {
    select(value);
    rename(value);
    edit(bank.templates[value] ?? '');
    report('');
  }
  return {
    bank,
    setBank,
    selected,
    select,
    name,
    rename,
    source,
    edit,
    options,
    configure,
    docs,
    remember,
    inherit,
    setInherit,
    saving,
    setSaving,
    notice,
    report,
    preview,
    changed,
    choose,
    references
  };
}
const messages = {
  template: 'Template saved. Save project defaults to use it automatically.',
  project: 'Project defaults saved.'
};
type EditorState = ReturnType<typeof useEditor>;
/** Persist only the requested document and retain unsaved edits on errors. */
function saver(props: Props, state: EditorState) {
  const {setSaving, report, bank, setBank, select} = state;
  const records = {
    template: {name: state.name, source: state.source},
    project: {template: state.selected, options: state.options, references: state.references}
  };
  async function save(type: 'template' | 'project') {
    setSaving(true);
    report('');
    const record = records[type];
    try {
      const data = await request(
        Bank,
        props.repository,
        {method: 'PUT'},
        JSON.stringify({type, revision: bank.revision, ...record})
      );
      const next = verify(data, props);
      setBank(next);
      if (type === 'template') select(records.template.name);
      report(messages[type]);
    } catch (error) {
      report(error instanceof Error ? error.message : 'Unable to save.');
    } finally {
      setSaving(false);
    }
  }
  return save;
}
type Save = ReturnType<typeof saver>;
/** Refuse a save that changes nothing, has no name or would replace another template. */
function isTemplateSaveBlocked({changed, name, selected, bank}: EditorState) {
  const isTaken = name !== selected && Object.hasOwn(bank.templates, name);
  return !changed || !name.trim() || isTaken || bank.builtins.includes(name);
}
/** Keep the shared template controls separate from per-project settings. */
function TemplateControls({state, save}: {state: EditorState; save: Save}) {
  const {selected, changed, bank, choose, name, rename, source, edit} = state;
  return (
    <>
      <label>
        Template
        <select
          value={selected}
          disabled={changed && !!bank.templates[selected]}
          onChange={(e) => choose(e.target.value)}
        >
          {!bank.templates[selected] && <option disabled value={selected} label={`Missing · ${selected}`} />}
          {Object.keys(bank.templates).map((key) => (
            <option key={key} value={key} label={bank.template === key ? `${key} · default` : key} />
          ))}
        </select>
      </label>
      <details>
        <summary>Template bank</summary>
        <p>Start from any template. Give it a new name to save a shared copy.</p>
        <label>
          Template name
          <input value={name} maxLength={80} onChange={(e) => rename(e.target.value)} />
        </label>
        <label>
          Jinja template
          <textarea value={source} onChange={(e) => edit(e.target.value)} />
        </label>
        <p>
          Optional YAML between <code>---</code> lines supplies defaults. Use <code>{'{{ roadmap_excerpt }}'}</code> for
          the task and its headings.
        </p>
        <button
          type="button"
          className="btn btn-sm"
          disabled={isTemplateSaveBlocked(state)}
          onClick={() => void save('template')}
        >
          {name === selected ? 'Update shared template' : 'Save new template'}
        </button>
        <button className="btn btn-sm" type="button" disabled={!changed} onClick={() => choose(selected)}>
          Discard template changes
        </button>
      </details>
    </>
  );
}
/** Save the selected template, defaults and documents for one repository. */
function ProjectControls({
  repository,
  state,
  save,
  isUndiscovered
}: {
  repository: string;
  state: EditorState;
  save: Save;
  /** Whether the roadmap read could not list the documents that this project needs. */
  isUndiscovered: boolean;
}) {
  const {options, configure, inherit, setInherit, docs, remember, changed, preview} = state;
  return (
    <details>
      <summary>Project defaults and documents</summary>
      <p>
        Save the selected template and these settings for <strong>{repository}</strong>.
      </p>
      <label>
        Project defaults (YAML)
        <textarea
          placeholder={'test_profile: rust\nskills: [rust-router]\ngates: [make test]'}
          value={options}
          onChange={(e) => configure(e.target.value)}
        />
      </label>
      <label className="flex items-baseline gap-2">
        <input type="checkbox" checked={inherit} onChange={(e) => setInherit(e.target.checked)} />
        <span>Use template documents</span>
      </label>
      <label>
        Reference documents
        <textarea
          aria-label="Reference documents"
          placeholder="docs/design.md"
          value={docs}
          disabled={inherit}
          onChange={(e) => remember(e.target.value)}
        />
      </label>
      <p>
        One path per line. Empty projects start with files from this repository’s docs directory. Only names enter the
        prompt.
      </p>
      {isUndiscovered && (
        <p role="status">
          Document discovery unavailable. Clear “Use template documents” to enter paths, or refresh the roadmap.
        </p>
      )}
      <button
        className="btn btn-primary btn-sm"
        type="button"
        disabled={changed || !preview?.result}
        onClick={() => void save('project')}
      >
        Save project defaults
      </button>
    </details>
  );
}
/** Present the current preview beside a project-specific document list. */
function Editor({props, initial}: {props: Props; initial: Settings}) {
  const state = useEditor(props, initial);
  const save = saver(props, state);
  const {saving, preview} = state;
  const controls = (
    <div className="prompt-bank">
      <fieldset disabled={props.locked || saving}>
        <TemplateControls state={state} save={save} />
        <ProjectControls
          repository={props.repository}
          state={state}
          save={save}
          isUndiscovered={props.suggestions === null && initial.documents.withFiles === 'discovered'}
        />
      </fieldset>
      <Feedback locked={props.locked} state={state} />
    </div>
  );
  return props.children(controls, preview?.result);
}
/** Clear the old preview while validating changes. */
function Feedback({locked, state}: {locked: boolean; state: EditorState}) {
  const {notice, preview} = state;
  return (
    <>
      {locked && <p>Reset the edited prompt to change its template.</p>}
      {notice && <p role="status">{notice}</p>}
      {preview?.error && <p role="alert">{preview.error}</p>}
      {!preview && <p role="status">Preparing preview…</p>}
    </>
  );
}
/**
 * Load portable configuration for one selected task.
 * After a failed read, an edited prompt stays available without the template controls.
 * @param props Workspace, source facts and the editable draft surface.
 * @returns A scoped template editor or a visible read error.
 */
export function PromptBank(props: Props) {
  const frame = useRead(endpoint(props.repository), Bank);
  if (!frame) return <section role="status">Loading templates…</section>;
  if (frame.data?.repository !== props.repository || frame.data.workspaceId !== props.workspace) {
    const alert = (
      <section role="alert">Cannot load project templates. Check the local configuration and reload.</section>
    );
    return props.locked ? props.children(alert) : alert;
  }
  return <Editor initial={frame.data} props={props} />;
}
