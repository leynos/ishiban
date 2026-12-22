/** @file Keep manual edits separate from the generated template. */
import {useState} from 'react';
import type {Catalogue, Issue} from '../../studio-contracts';
import {CopyButton, DispatchBuilder} from './dispatch-builder';
import {
  buildStudioPrompt,
  estimatePromptMetrics,
  ISSUE_CONTEXT_SKILL_OPTIONS,
  issueBranch,
  promptBranchMismatch,
  STUDIO_RECIPES,
  updatePromptSkillInstructions
} from './prompt-composer';

interface Props {
  issues: Issue[];
  workspace: string;
  catalogue: Catalogue | undefined;
  parents: readonly {sessionId: string; title: string}[];
}
/**
 * An untouched draft follows lazy detail reads. Reset explicitly applies a new template after edits.
 * @param issues Selected issues in bundle order.
 * @param workspace Lody workspace selector.
 * @param catalogue Validated Lody resources when available.
 * @param parents Eligible sessions in this repository.
 * @returns Editor and command preview.
 */
export function IssueComposer({issues, workspace, catalogue, parents}: Props) {
  const [recipeId, setRecipe] = useState('execplan');
  const [skills, setSkills] = useState(['rust-router', 'hexagonal-architecture']);
  const [context, setContext] = useState({
    includeCoderabbitPrompt: true,
    includePostInstructions: true,
    includeRoadmapAnchors: true
  });
  const bundle = issues.map((item) => item.issueNumber).join(',');
  const [drafts, setDrafts] = useState(new Map<string, string>());
  const [branches, setBranches] = useState(new Map<string, string>());
  const draft = drafts.get(bundle) ?? null;
  function setDraft(value: string | null) {
    const next = new Map(drafts);
    if (value === null) next.delete(bundle);
    else next.set(bundle, value);
    setDrafts(next);
  }
  function setBranch(value: string) {
    const next = new Map(branches);
    next.set(bundle, value);
    setBranches(next);
  }
  const issue = issues[0];
  if (!issue)
    return (
      <section>
        <h2>02 / Prompt</h2>
        <p>Select an open issue to begin.</p>
      </section>
    );
  const branch = branches.get(bundle) ?? issueBranch(issue);
  const template = buildStudioPrompt({issues, recipeId, selectedSkills: skills, branch, ...context});
  const prompt = draft ?? template;
  const hasBranchMismatch = draft !== null && promptBranchMismatch(draft, branch);
  const metrics = estimatePromptMetrics(prompt);
  function toggle(values: string[], enabled: boolean) {
    const next = enabled ? [...skills, ...values] : skills.filter((skill) => !values.includes(skill));
    setSkills(next);
    if (drafts.size > 0) {
      const updated = new Map<string, string>();
      for (const [key, text] of drafts) updated.set(key, updatePromptSkillInstructions(text, next));
      setDrafts(updated);
    }
  }
  return (
    <>
      <section>
        <h2>02 / Compose</h2>
        {issues.length > 1 && <strong>Bundling {issues.length} issues</strong>}
        {issues.map((item) => (
          <details key={item.issueNumber}>
            <summary>
              #{item.issueNumber} · Issue brief {item.isBodyTruncated && '· truncated'}{' '}
              {item.coderabbitPromptMarkdown && <span className="badge badge-success">CodeRabbit combined prompt</span>}
            </summary>
            <p className="whitespace-pre-wrap">{item.bodyMarkdown}</p>
          </details>
        ))}
        <label>
          Recipe
          <select value={recipeId} onChange={(e) => setRecipe(e.target.value)}>
            {STUDIO_RECIPES.map((recipe) => (
              <option key={recipe.id} value={recipe.id}>
                {recipe.name}
              </option>
            ))}
          </select>
        </label>
        <fieldset className="flex flex-wrap gap-x-3">
          <legend>Skills · codegraph-mcp included</legend>
          {ISSUE_CONTEXT_SKILL_OPTIONS.map((option) => (
            <label key={option.label}>
              <input
                type="checkbox"
                checked={option.values.every((skill) => skills.includes(skill))}
                onChange={(e) => toggle(option.values, e.target.checked)}
              />{' '}
              {option.label}
            </label>
          ))}
        </fieldset>
        <fieldset className="flex flex-wrap gap-x-3">
          <legend>Context</legend>
          {(
            [
              ['includeCoderabbitPrompt', 'CodeRabbit'],
              ['includeRoadmapAnchors', 'Roadmap'],
              ['includePostInstructions', 'PR instructions']
            ] as const
          ).map(([key, name]) => (
            <label key={key}>
              <input
                type="checkbox"
                checked={context[key]}
                onChange={(e) => setContext({...context, [key]: e.target.checked})}
              />{' '}
              {name}
            </label>
          ))}
        </fieldset>
        <textarea aria-label="Composed prompt" value={prompt} onChange={(e) => setDraft(e.target.value)} />
        <p>
          {metrics.characters} characters · ≈ {metrics.estimatedTokens} tokens
        </p>
        {draft !== null && <p>Manual draft · Reset to apply recipe or context changes.</p>}
        {hasBranchMismatch && <p role="status">Draft branch does not match command branch ({branch.trim()}).</p>}
        <button className="btn btn-sm mr-2" type="button" onClick={() => setDraft(null)}>
          Reset template
        </button>
        <CopyButton label="Copy prompt" text={prompt} />
      </section>
      <DispatchBuilder
        issue={issue}
        workspace={workspace}
        prompt={prompt}
        catalogue={catalogue}
        parents={parents}
        branch={branch}
        setBranch={setBranch}
      />
    </>
  );
}
