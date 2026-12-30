/** @file Keep manual edits separate from the generated template. */
import type {Catalogue, Issue} from '../../studio-contracts';
import {CodexControls} from './codex-controls';
import type {CommandParent} from './command-parents';
import {CommonControls} from './common-controls';
import {
  canCopyContinuedCommand,
  commandBranches,
  copyablePrompt,
  hasStaleContinuation,
  hasStaleDraftBase
} from './issue-composer-policy';
import {bundleKey, type ComposerMemory, type ComposerState, useParent} from './composer-memory';
import {CopyButton, DispatchBuilder} from './dispatch-builder';
import {
  buildStudioPrompt,
  estimatePromptMetrics,
  issueBranch,
  promptBranchMismatch,
  type BasePullRequest
} from './prompt-composer';

interface Props {
  issues: Issue[];
  workspace: string;
  catalogue: Catalogue | undefined;
  parents: readonly CommandParent[];
  scope: string;
  memory: ComposerMemory;
  openPrs: readonly (BasePullRequest & {isDraft: boolean})[];
  arePrsCurrent: boolean;
  arePrsTruncated: boolean;
  refreshPrs: () => void;
}
/** Show each bundled issue's source text beside the prompt built from it. */
function IssueBriefs({issues}: Pick<Props, 'issues'>) {
  return (
    <>
      {issues.length > 1 && <strong>Bundling {issues.length} issues</strong>}
      {issues.map((item) => (
        <details key={item.issueNumber}>
          <summary>
            #{item.issueNumber} · Issue brief {item.state === 'closed' && '· closed'}{' '}
            {item.isBodyTruncated && '· truncated'}{' '}
            {item.coderabbitPromptMarkdown && <span className="badge badge-success">Combined coding plan</span>}
          </summary>
          <p className="whitespace-pre-wrap">{item.bodyMarkdown}</p>
        </details>
      ))}
    </>
  );
}
/** Warn about a manual draft that names a branch the session will not use. */
function BranchWarning({draft, branch}: {draft: string | null; branch: string | null}) {
  if (draft === null || !promptBranchMismatch(draft, branch)) return null;
  if (branch === null) return <p role="status">Draft names a branch, but a child session uses its parent's branch.</p>;
  if (!branch.trim()) return <p role="status">Draft names a branch, but the command specifies no branch.</p>;
  return <p role="status">Draft branch does not match selected work branch ({branch.trim()}).</p>;
}
/** Update one bundle's manual text without disturbing other bundles. */
function updateBundleDraft(memory: ComposerMemory, bundle: string, value: string | null) {
  const next = new Map(memory.state.drafts);
  if (value === null) next.delete(bundle);
  else next.set(bundle, value);
  memory.update({drafts: next});
}
/** Render one generated template from values that can also be changed together. */
function templateFor(
  issues: Issue[],
  state: ComposerState,
  work: {
    branch: string | null;
    basePr: BasePullRequest | null;
    hasExplicitBranch: boolean;
  }
) {
  const {recipeId, skills, context, verb, execPlan, shouldContinue} = state;
  return buildStudioPrompt({
    issues,
    recipeId,
    selectedSkills: skills,
    branch: work.branch,
    hasExplicitBranch: work.hasExplicitBranch,
    verb,
    execPlan,
    shouldContinue,
    basePr: work.basePr,
    ...context
  });
}
/** Compile only verified base choices; an old manual draft never supplies PR evidence. */
function composedTemplate({
  issues,
  state,
  branch,
  hasExplicitBranch,
  basePr,
  error
}: {
  issues: Issue[];
  state: ComposerState;
  branch: string | null;
  hasExplicitBranch: boolean;
  basePr: BasePullRequest | null;
  error: string | null;
}) {
  if (error) return {template: '', error};
  try {
    return {template: templateFor(issues, state, {branch, basePr, hasExplicitBranch}), error: null};
  } catch (error) {
    return {template: '', error: error instanceof Error ? error.message : 'Prompt controls are invalid.'};
  }
}
/** Keep an old base selection visible as invalid when the list changes. */
function selectedBase(state: ComposerState, bundle: string, openPrs: Props['openPrs'], arePrsCurrent: boolean) {
  const number = state.recipeId === 'codex' ? state.basePrNumbers.get(bundle) : undefined;
  const basePr = openPrs.find((pr) => pr.number === number) ?? null;
  if (!number) return {basePr, error: null};
  if (arePrsCurrent && basePr) return {basePr, error: null};
  const error = 'Selected base PR is no longer verified open. Refresh the PR list or clear the selection.';
  return {basePr, error};
}
const SECTION_BREAK = '\n\n---\n\n';
/** Identify only the generated delivery section after the issue source. */
function deliveryTail(template: string) {
  const tail = template.split(SECTION_BREAK).at(-1) ?? '';
  return /^(?:Following implementation|Deliver the design)/u.test(tail) ? tail : '';
}
interface DraftRevision {
  draft: string;
  oldTemplate: string;
  newTemplate: string;
}
/** Replace generated delivery text while preserving any operator suffix. */
function replaceDelivery({draft, oldTemplate, newTemplate}: DraftRevision) {
  const oldDelivery = deliveryTail(oldTemplate);
  const newDelivery = deliveryTail(newTemplate);
  if (oldDelivery)
    return draft.replace(`${SECTION_BREAK}${oldDelivery}`, newDelivery ? `${SECTION_BREAK}${newDelivery}` : '');
  return newDelivery ? `${draft}${SECTION_BREAK}${newDelivery}` : draft;
}
/** Replace only generated bookends, leaving issue text and operator additions alone. */
function replaceGeneratedSections({draft, oldTemplate, newTemplate}: DraftRevision) {
  const oldOpening = oldTemplate.split(SECTION_BREAK)[0] ?? '';
  const newOpening = newTemplate.split(SECTION_BREAK)[0] ?? '';
  return replaceDelivery({draft: draft.replace(oldOpening, () => newOpening), oldTemplate, newTemplate});
}
/** Update known generated paragraphs in a manual draft, retaining all other edits. */
function updateCodexDraft({
  memory,
  change,
  issues,
  branch,
  hasExplicitBranch,
  bundle,
  openPrs,
  arePrsCurrent
}: {
  memory: ComposerMemory;
  change: Partial<ComposerState>;
  issues: Issue[];
  branch: string | null;
  hasExplicitBranch: boolean;
  bundle: string;
  openPrs: Props['openPrs'];
  arePrsCurrent: boolean;
}) {
  const draft = memory.state.drafts.get(bundle);
  const nextState = {...memory.state, ...change};
  if (draft === undefined) {
    memory.update(change);
    return;
  }
  const oldBase = selectedBase(memory.state, bundle, openPrs, arePrsCurrent);
  const newBase = selectedBase(nextState, bundle, openPrs, arePrsCurrent);
  if (oldBase.error || newBase.error) {
    memory.update(change);
    return;
  }
  try {
    const oldTemplate = templateFor(issues, memory.state, {branch, basePr: oldBase.basePr, hasExplicitBranch});
    const newTemplate = templateFor(issues, nextState, {branch, basePr: newBase.basePr, hasExplicitBranch});
    const revised = replaceGeneratedSections({draft, oldTemplate, newTemplate});
    memory.update({...change, drafts: new Map([...memory.state.drafts, [bundle, revised]])});
  } catch {
    memory.update(change);
  }
}
interface EditorProps {
  issues: Issue[];
  prompt: string;
  draft: string | null;
  branch: string | null;
  basePr: BasePullRequest | null;
  isDraftUnsafe: boolean;
  error: string | null;
  bundle: string;
  memory: ComposerMemory;
  openPrs: NonNullable<Props['openPrs']>;
  arePrsCurrent: boolean;
  arePrsTruncated: boolean;
  refreshPrs: () => void;
  updateCodex: (change: Partial<ComposerState>) => void;
  setDraft: (value: string | null) => void;
}
/** Keep the editable draft and settings outside command construction. */
function EditorPanel({
  issues,
  prompt,
  draft,
  branch,
  basePr,
  isDraftUnsafe,
  error,
  bundle,
  memory,
  openPrs,
  arePrsCurrent,
  arePrsTruncated,
  refreshPrs,
  updateCodex,
  setDraft
}: EditorProps) {
  const metrics = estimatePromptMetrics(prompt);
  return (
    <section>
      <h2>02 / Compose</h2>
      <IssueBriefs issues={issues} />
      <CommonControls memory={memory} />
      {memory.state.recipeId === 'codex' && (
        <CodexControls
          memory={memory}
          bundle={bundle}
          openPrs={openPrs}
          arePrsCurrent={arePrsCurrent}
          arePrsTruncated={arePrsTruncated}
          refreshPrs={refreshPrs}
          update={updateCodex}
        />
      )}
      <textarea aria-label="Composed prompt" value={prompt} onChange={(e) => setDraft(e.target.value)} />
      <p>
        {metrics.characters} characters · ≈ {metrics.estimatedTokens} tokens
      </p>
      {draft !== null && <p>Manual draft · Reset to apply recipe or context changes.</p>}
      {error && <p role="alert">{error}</p>}
      {hasStaleDraftBase({basePr, draft, prompt}) && (
        <p role="status">Manual draft does not name the selected base PR head. Reset or update it before copying.</p>
      )}
      {isDraftUnsafe && (
        <p role="status">Manual draft has stale branch instructions. Reset or update it before copying.</p>
      )}
      <BranchWarning draft={draft} branch={branch} />
      <button className="btn btn-sm mr-2" type="button" onClick={() => setDraft(null)}>
        Reset template
      </button>
      <CopyButton label="Copy prompt" text={copyablePrompt({prompt, error, isDraftUnsafe})} />
    </section>
  );
}
/** Render an instruction while no issue is selected. */
function EmptyIssueSelection() {
  return (
    <section>
      <h2>02 / Prompt</h2>
      <p>Select an open issue to begin.</p>
    </section>
  );
}

/**
 * An untouched draft follows lazy detail reads. Reset explicitly applies a new template after edits.
 * @param issues Selected issues in bundle order.
 * @param workspace Lody workspace selector.
 * @param catalogue Validated Lody resources when available.
 * @param parents Sessions whose upstream identity is proven for this workspace.
 * @param scope Workspace that owns the edits, stable while catalogues load.
 * @param memory Edits that outlive this component.
 * @param openPrs Verified open same-repository prerequisite heads.
 * @param arePrsCurrent Whether the list's evidence is current.
 * @param arePrsTruncated Whether the bounded list may omit further PRs.
 * @param refreshPrs Revalidate the available prerequisite list.
 * @returns Editor and command preview.
 */
export function IssueComposer({
  issues,
  workspace,
  catalogue,
  parents,
  scope,
  memory,
  openPrs,
  arePrsCurrent,
  arePrsTruncated,
  refreshPrs
}: Props) {
  const {drafts, branches} = memory.state;
  const {parent, setParent} = useParent(parents);
  const bundle = bundleKey(scope, issues);
  const draft = drafts.get(bundle) ?? null;
  const setDraft = (value: string | null) => updateBundleDraft(memory, bundle, value);
  const setBranch = (value: string) => memory.update({branches: new Map([...branches, [bundle, value]])});
  const issue = issues[0];
  if (!issue) return <EmptyIssueSelection />;
  const branch = branches.get(bundle) ?? issueBranch(issue);
  const sessionBranch = parent.externalId ? null : branch;
  const hasExplicitBranch = Boolean(branches.get(bundle)?.trim());
  const {basePr, error: baseError} = selectedBase(memory.state, bundle, openPrs, arePrsCurrent);
  const {template, error: composeError} = composedTemplate({
    issues,
    state: memory.state,
    branch: sessionBranch,
    hasExplicitBranch,
    basePr,
    error: baseError
  });
  const prompt = draft ?? template;
  const isDraftUnsafe =
    hasStaleDraftBase({basePr, draft, prompt}) ||
    hasStaleContinuation({state: memory.state, draft, prompt, hasExplicitBranch, branch: sessionBranch});
  const command = commandBranches({state: memory.state, hasExplicitBranch, branch, basePr});
  const canCopyCommand = canCopyContinuedCommand({
    state: memory.state,
    hasExplicitBranch,
    hasParent: Boolean(parent.externalId),
    basePr
  });
  return (
    <>
      <EditorPanel
        issues={issues}
        prompt={prompt}
        draft={draft}
        branch={sessionBranch}
        basePr={basePr}
        isDraftUnsafe={isDraftUnsafe}
        error={composeError}
        bundle={bundle}
        memory={memory}
        openPrs={openPrs}
        arePrsCurrent={arePrsCurrent}
        arePrsTruncated={arePrsTruncated}
        refreshPrs={refreshPrs}
        setDraft={setDraft}
        updateCodex={(change) =>
          updateCodexDraft({
            memory,
            change,
            issues,
            branch: sessionBranch,
            hasExplicitBranch,
            bundle,
            openPrs,
            arePrsCurrent
          })
        }
      />
      <DispatchBuilder
        repository={issue.repository}
        initialBranch={branch}
        initialTitle={`#${issue.issueNumber} ${issue.title}`}
        workspace={workspace}
        prompt={copyablePrompt({prompt, error: composeError, isDraftUnsafe})}
        catalogue={catalogue}
        parents={parents}
        parent={parent}
        setParent={setParent}
        {...command}
        setBranch={setBranch}
        canCopyCommand={canCopyCommand}
      />
    </>
  );
}
