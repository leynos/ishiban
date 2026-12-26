/** @file Prepare one task's prompt and Lody command from a shared branch. */
import {useState, type ReactNode} from 'react';
import type {Catalogue} from '../../studio-contracts';
import type {CommandParent} from './command-parents';
import {useParent} from './composer-memory';
import {CopyButton, DispatchBuilder} from './dispatch-builder';
import {PromptBank} from './prompt-bank';
import type {Task} from './roadmap';

/** Operator edits that outlive a task switch or a data refresh. */
export interface SavedDraft {
  /** Edited prompt and the branch it was written for, or null while the template supplies it. */
  prompt: {text: string; branch: string} | null;
  /** Typed branch, or null to follow the suggestion. */
  branch: string | null;
}
interface Context {
  repository: string;
  workspace: string;
  isDemo: boolean;
  catalogue: Catalogue | undefined;
  commandParents: readonly CommandParent[];
}
interface Prepared {
  prompt: string;
  branch: string;
}
const untouched: SavedDraft = {prompt: null, branch: null};

/** Mirror each edit into page memory, so a remount restores it. */
function useDraft(drafts: Map<string, SavedDraft>, key: string) {
  const [draft, setDraft] = useState(drafts.get(key) ?? untouched);
  function update(change: Partial<SavedDraft>) {
    const next = {...draft, ...change};
    drafts.set(key, next);
    setDraft(next);
  }
  return {draft, update};
}
/** Overlay the operator's edits on the latest suggestion, which may still be loading. */
function resolveDraft(draft: SavedDraft, result: Prepared | undefined) {
  const suggestion = result ?? {prompt: '', branch: ''};
  const edited = draft.prompt ?? {text: suggestion.prompt, branch: result?.branch};
  return {prompt: edited.text, written: edited.branch, branch: draft.branch ?? suggestion.branch};
}
// Git also allows these in a branch name. Quotes and backticks are left out, because prose puts them around names.
const nameCharacter = String.raw`[\p{L}\p{N}_/+@#$%&=-]`;
const punctuation = String.raw`[.,;!(){}\]]`;
/** Find a whole branch name, so `suggest` is not found inside `suggested`, `suggest/two` or `suggest+two`. */
function namesBranch(prompt: string, branch: string): boolean {
  const literal = branch.replaceAll(/[$()*+./?[\\\]^{|}]/g, String.raw`\$&`);
  // Punctuation ends a name only when no more of the name follows it.
  const before = `(?<!(?:${nameCharacter}|\\.)${punctuation}*)`;
  return new RegExp(`${before}${literal}(?!${punctuation}*${nameCharacter})`, 'u').test(prompt);
}
/** Tell whether an edited prompt names the command's branch and no longer names the old one. */
function hasReplacedBranch({prompt, written, branch}: Prepared & {written: string}): boolean {
  return namesBranch(prompt, branch) && !namesBranch(prompt, written);
}
/** Explain a prompt that was prepared for a branch other than the command's. */
function branchNotice({prompt, written, branch}: ReturnType<typeof resolveDraft>, isEdited: boolean): string {
  if (written === undefined || written === branch) return '';
  if (!branch) return `The prompt was written for branch ${written}. The command sets no branch.`;
  // The operator may already have corrected the edited text by hand.
  if (isEdited && hasReplacedBranch({prompt, written, branch})) return '';
  return `The prompt was written for branch ${written}. The command uses ${branch}. Change one to match.`;
}
/** Explain a prompt that names a branch although a parent session supplies it. */
function childNotice({prompt, written = '', branch}: ReturnType<typeof resolveDraft>): string {
  const named = [written, branch].find((name) => name && namesBranch(prompt, name));
  return named ? `The prompt names branch ${named}. A child session uses its parent's branch.` : '';
}
/** Suggest a readable branch without a request in Demo. */
function demoBranch(task: Task): string {
  const slug = task.title
    .toLowerCase()
    .replaceAll(/[^a-z0-9]+/g, '-')
    .slice(0, 48)
    .replace(/-+$/, '');
  return `roadmap-${task.anchor}-${slug || 'task'}`;
}
/** Edit, restore or copy the prompt without touching the saved template. */
function PromptEditor({prompt, edit, reset}: {prompt: string; edit: (text: string) => void; reset: () => void}) {
  return (
    <>
      <textarea aria-label="Roadmap prompt" value={prompt} onChange={(e) => edit(e.target.value)} />
      <button className="btn btn-sm mr-2" type="button" onClick={reset}>
        Reset template
      </button>
      <CopyButton label="Copy prompt" text={prompt} />
    </>
  );
}
/**
 * Assemble a prompt from the actual task block, preserving acceptance criteria.
 * The template preview and the command both use the operator's branch.
 * @param context Repository, workspace, catalogue and proven parents.
 * @param task Selected task with its source lines.
 * @param path Roadmap path within the repository.
 * @param suggestions Verified document paths for this source revision.
 * @param drafts Page-owned memory of operator edits.
 * @param draftKey Memory key when the task anchor is not unique.
 * @returns Prompt editor beside the command preview.
 */
export function Draft({
  context,
  task,
  path,
  drafts,
  suggestions,
  draftKey
}: {
  context: Context;
  task: Task;
  path: string;
  drafts: Map<string, SavedDraft>;
  suggestions: readonly string[] | null | undefined;
  draftKey?: string;
}) {
  const [recipe, setRecipe] = useState('Implement');
  const {draft, update} = useDraft(drafts, draftKey ?? task.anchor);
  const {repository, workspace, catalogue, commandParents} = context;
  const {parent, setParent} = useParent(commandParents);
  const title = `(${task.anchor}) ${task.title}`;
  const isEdited = draft.prompt !== null;
  function compose(controls: ReactNode, result?: Prepared) {
    const resolved = resolveDraft(draft, result);
    const {prompt, written, branch} = resolved;
    const notice = parent.externalId ? childNotice(resolved) : branchNotice(resolved, isEdited);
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
          {notice && <p role="status">{notice}</p>}
          {written !== undefined && (
            <PromptEditor
              prompt={prompt}
              edit={(text) => update({prompt: {text, branch: written}})}
              reset={() => update({prompt: null})}
            />
          )}
        </section>
        <DispatchBuilder
          {...{repository, workspace, catalogue, prompt, branch}}
          parents={commandParents}
          parent={parent}
          setParent={setParent}
          setBranch={(value) => update({branch: value})}
          initialTitle={title}
        />
      </>
    );
  }
  if (!context.isDemo)
    return (
      <PromptBank {...{repository, workspace, task, path, suggestions}} branch={draft.branch ?? ''} locked={isEdited}>
        {compose}
      </PromptBank>
    );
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
      <select disabled={isEdited} value={recipe} onChange={(e) => setRecipe(e.target.value)}>
        <option>Implement</option>
        <option>Write an ExecPlan for</option>
        <option>Review the implementation of</option>
      </select>
    </label>,
    {branch: draft.branch ?? demoBranch(task), prompt}
  );
}
