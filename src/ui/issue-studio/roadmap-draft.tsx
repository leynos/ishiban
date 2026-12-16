/** @file Preserve independent prompt drafts for both roadmap formats. */
import {useState} from 'react';
import {CopyButton, DispatchBuilder} from './dispatch-builder';
import {PromptBank} from './prompt-bank';
import type {Task} from './roadmap';
import type {Props} from './roadmap-page';
/** Assemble a prompt from the actual task block, preserving acceptance criteria.
 * @param context Current workspace and repository.
 * @param task Source task.
 * @param path Roadmap path.
 * @param drafts Retained local edits.
 * @param draftKey Optional fallback index for duplicate numbers.
 * @returns Prompt and dispatch forms.
 */
export function Draft({
  context,
  task,
  path,
  drafts,
  draftKey
}: {
  context: Pick<Props, 'repository' | 'workspace' | 'catalogue' | 'parents' | 'isDemo'>;
  task: Task;
  path: string;
  drafts: Map<string, string>;
  draftKey?: string;
}) {
  const [recipe, setRecipe] = useState('Implement');
  const key = draftKey ?? task.anchor;
  const [edited, setEdited] = useState<string | null>(drafts.get(key) ?? null);
  const {repository, workspace, catalogue, parents} = context;
  const title = `(${task.anchor}) ${task.title}`;
  function compose(controls: React.ReactNode, result?: {prompt: string; branch: string}) {
    const prompt = edited ?? result?.prompt ?? '';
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
          {result && (
            <>
              <textarea
                aria-label="Roadmap prompt"
                value={prompt}
                onChange={(e) => {
                  drafts.set(key, e.target.value);
                  setEdited(e.target.value);
                }}
              />
              <button
                className="btn btn-sm mr-2"
                type="button"
                onClick={() => {
                  drafts.delete(key);
                  setEdited(null);
                }}
              >
                Reset template
              </button>
              <CopyButton label="Copy prompt" text={prompt} />
            </>
          )}
        </section>
        {result && (
          <DispatchBuilder
            {...{repository, workspace, catalogue, parents, prompt}}
            initialBranch={result.branch}
            initialTitle={title}
          />
        )}
      </>
    );
  }
  if (!context.isDemo)
    return (
      <PromptBank {...{repository, workspace, task, path}} locked={edited !== null}>
        {compose}
      </PromptBank>
    );
  const branch = `roadmap-${task.anchor}-${
    task.title
      .toLowerCase()
      .replaceAll(/[^a-z0-9]+/g, '-')
      .slice(0, 48)
      .replace(/-+$/, '') || 'task'
  }`;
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
      <select disabled={edited !== null} value={recipe} onChange={(e) => setRecipe(e.target.value)}>
        <option>Implement</option>
        <option>Write an ExecPlan for</option>
        <option>Review the implementation of</option>
      </select>
    </label>,
    {branch, prompt}
  );
}
