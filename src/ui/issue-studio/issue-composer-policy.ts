/** @file Keep copy safety and continuation branch choices independent of React. */
import type {ComposerState} from './composer-memory';
import {type BasePullRequest, promptBranchMismatch} from './prompt-composer';

interface DraftBase {
  basePr: BasePullRequest | null;
  draft: string | null;
  prompt: string;
}

/**
 * Reject an old manual draft that does not identify its selected base.
 * @param basePr Selected prerequisite PR.
 * @param draft Manual draft, when present.
 * @param prompt Current prompt text.
 * @returns Whether the draft cannot be copied safely.
 */
export function hasStaleDraftBase({basePr, draft, prompt}: DraftBase) {
  if (basePr === null || draft === null) return false;
  return !prompt.includes(`Starting ref: ${basePr.headRef}`);
}

/**
 * Reject old generated branch creation text after Continue is selected.
 * @param state Current recipe controls.
 * @param draft Manual draft, when present.
 * @param prompt Current prompt text.
 * @param branch Session branch, when present.
 * @param hasExplicitBranch Whether the user supplied the branch.
 * @returns Whether the draft still describes creating a different branch.
 */
export function hasStaleContinuation({
  state,
  draft,
  prompt,
  hasExplicitBranch,
  branch
}: {
  state: ComposerState;
  draft: string | null;
  prompt: string;
  hasExplicitBranch: boolean;
  branch: string | null;
}) {
  if (state.recipeId !== 'codex') return false;
  if (!state.shouldContinue || draft === null) return false;
  if (/^Rename this branch\b/mu.test(prompt)) return true;
  return promptBranchMismatch(prompt, hasExplicitBranch ? branch : null);
}

/**
 * Require an identified starting ref only for a copied continuation command.
 * @param state Current recipe controls.
 * @param hasExplicitBranch Whether the user chose a branch.
 * @param hasParent Whether the command uses a verified parent session.
 * @param basePr Selected prerequisite PR.
 * @returns Whether the Lody command may be copied.
 */
export function canCopyContinuedCommand({
  state,
  hasExplicitBranch,
  hasParent,
  basePr
}: {
  state: ComposerState;
  hasExplicitBranch: boolean;
  hasParent: boolean;
  basePr: BasePullRequest | null;
}) {
  if (state.recipeId !== 'codex' || !state.shouldContinue) return true;
  if (hasExplicitBranch || hasParent) return true;
  return basePr !== null;
}

/**
 * Never put a suggested new-work branch in a continuation command.
 * @param state Current recipe controls.
 * @param hasExplicitBranch Whether the user chose a branch.
 * @param branch Current work branch.
 * @param basePr Verified prerequisite PR.
 * @returns The editable branch and optional starting ref for new stacked work.
 */
export function commandBranches({
  basePr,
  state,
  hasExplicitBranch,
  branch
}: {
  state: ComposerState;
  hasExplicitBranch: boolean;
  branch: string;
  basePr: BasePullRequest | null;
}) {
  const startingRef = basePr?.headRef;
  if (state.recipeId !== 'codex' || !state.shouldContinue) return {branch, startingRef};
  if (hasExplicitBranch) return {branch, startingRef: undefined};
  return {branch: '', startingRef};
}

/**
 * Give prompt and command copy actions the same safety outcome.
 * @param prompt Current prompt text.
 * @param error Blocking validation error, when present.
 * @param isDraftUnsafe Whether manual edits conflict with current controls.
 * @returns Copyable text or an empty string that disables the action.
 */
export function copyablePrompt({
  prompt,
  error,
  isDraftUnsafe
}: {
  prompt: string;
  error: string | null;
  isDraftUnsafe: boolean;
}) {
  if (error) return '';
  if (isDraftUnsafe) return '';
  return prompt;
}
