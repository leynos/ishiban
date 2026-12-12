/** @file Share primary-PR target facts and formatting across board surfaces. */
import type {Session} from '../contracts';
import branchConstants from './primary-pr-branch.generated.json';

export const DEFAULT_PR_TARGET_BRANCH = branchConstants.defaultBranchFallback;

export interface PrimaryPrTargetCue {
  readonly isNonDefaultTarget: boolean;
  readonly baseRefName: string | null;
  readonly defaultBranchName: string;
  readonly isDefaultAssumed: boolean;
  readonly label: string;
}

/** Append the assumed-default qualifier when the repository default is unknown. */
function assumedSuffix(isDefaultAssumed: boolean): string {
  return isDefaultAssumed ? '; assumed' : '';
}

/** Build the accessible target label shared by marks and list controls. */
function targetLabel(
  isNonDefaultTarget: boolean,
  baseRefName: string | null,
  defaultBranchName: string,
  isDefaultAssumed: boolean
): string {
  if (!isNonDefaultTarget) {
    return baseRefName ? `PR targets ${baseRefName} (default${assumedSuffix(isDefaultAssumed)})` : '';
  }
  if (baseRefName) {
    const assumedNote = isDefaultAssumed ? ' (repository default unavailable; assumed)' : '';
    return `PR targets ${baseRefName} instead of ${defaultBranchName}${assumedNote}`;
  }
  return `PR targets non-default branch (default: ${defaultBranchName}${assumedSuffix(isDefaultAssumed)})`;
}

/**
 * Describe collector-classified non-default primary PR target evidence.
 * @param session Root context session owning pull-request associations.
 * @returns Whether the primary PR targets a non-default branch and its accessible label.
 */
export function primaryPrTargetOf(session: Session): PrimaryPrTargetCue {
  const isNonDefaultTarget = session.hasNonDefaultPrTarget === true;
  const baseRefName = session.primaryPrBaseRef?.trim() || null;
  const suppliedDefault = session.primaryPrDefaultBranch?.trim() || null;
  const isDefaultAssumed = suppliedDefault === null;
  const defaultBranchName = suppliedDefault || DEFAULT_PR_TARGET_BRANCH;
  return {
    isNonDefaultTarget,
    baseRefName,
    defaultBranchName,
    isDefaultAssumed,
    label: targetLabel(isNonDefaultTarget, baseRefName, defaultBranchName, isDefaultAssumed)
  };
}

/** Describe one known non-default target for the inspector. */
function nonDefaultDescription(facts: PrimaryPrTargetCue): string {
  if (facts.baseRefName) {
    return `${facts.baseRefName} (non-default; default: ${facts.defaultBranchName}${assumedSuffix(facts.isDefaultAssumed)})`;
  }
  return `Non-default branch (default: ${facts.defaultBranchName}${assumedSuffix(facts.isDefaultAssumed)})`;
}

/** Describe one known default target, or omit an unavailable base ref. */
function defaultDescription(facts: PrimaryPrTargetCue): string | null {
  if (facts.baseRefName === null) {
    return null;
  }
  return `${facts.baseRefName} (default${assumedSuffix(facts.isDefaultAssumed)})`;
}

/**
 * Format primary-PR target provenance for the inspector.
 * @param session Root context session owning pull-request associations.
 * @returns A human-readable target description, or null when none is known.
 */
export function primaryPrTargetDescription(session: Session): string | null {
  const facts = primaryPrTargetOf(session);
  return facts.isNonDefaultTarget ? nonDefaultDescription(facts) : defaultDescription(facts);
}
