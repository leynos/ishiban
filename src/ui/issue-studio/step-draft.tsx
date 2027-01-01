/** @file Edit a full-step prompt independently of task drafts. */
import {useState} from 'react';
import type {StepPrompt} from '../gist/step-prompt';
import {PromptBank} from './prompt-bank';
import {PromptEditor, SourceMarkdown, type SavedDraft} from './roadmap-draft';

interface Props {
  repository: string;
  workspace: string;
  step: StepPrompt;
  drafts: Map<string, SavedDraft>;
  suggestions: readonly string[] | null | undefined;
}

/** Keep operator edits for one step even when source data refreshes.
 * @param repository Selected project.
 * @param workspace Selected workspace.
 * @param step Verified full-step source facts.
 * @param drafts Revision-scoped page memory.
 * @param suggestions Discovered documents for this revision.
 * @returns Copy-only prompt editor with bank controls.
 */
export function StepDraft({repository, workspace, step, drafts, suggestions}: Props) {
  const key = `step:${step.number}`;
  const [edited, setEdited] = useState<string | null>(drafts.get(key)?.prompt?.text ?? null);
  function edit(text: string, branch: string) {
    drafts.set(key, {prompt: {text, branch}, branch: null});
    setEdited(text);
  }
  function reset() {
    drafts.delete(key);
    setEdited(null);
  }
  return (
    <section>
      <h2>
        Step {step.number}: {step.title}
      </h2>
      <p>
        Project {repository} · Phase {step.phaseNumber}: {step.phaseTitle}
      </p>
      <SourceMarkdown label="Full step Markdown" markdown={step.markdown} />
      <PromptBank {...{repository, workspace, step, suggestions}} path={step.path} branch="" locked={edited !== null}>
        {(controls, result) => {
          const prompt = edited ?? result?.prompt;
          return (
            <>
              {controls}
              {result?.branch && (
                <p>
                  Suggested branch: <code>{result.branch}</code>
                </p>
              )}
              {prompt !== undefined && (
                <PromptEditor
                  kind="step"
                  prompt={prompt}
                  edit={(text) => edit(text, result?.branch ?? '')}
                  reset={reset}
                />
              )}
            </>
          );
        }}
      </PromptBank>
    </section>
  );
}
