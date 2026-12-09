/** @file Share primary-PR target facts and formatting across board surfaces. */
import type {Session} from '../contracts';

export const DEFAULT_PR_TARGET_BRANCH = 'main';

export interface PrimaryPrTargetCue {
  readonly isNonDefaultTarget: boolean;
  readonly baseRefName: string | null;
  readonly defaultBranchName: string;
  readonly label: string;
}

/**
 * Describe collector-classified non-default primary PR target evidence.
 * @param session Root context session owning pull-request associations.
 * @returns Whether the primary PR targets a non-default branch and its accessible label.
 */
export function primaryPrTargetOf(session: Session): PrimaryPrTargetCue {
  const isNonDefaultTarget = session.hasNonDefaultPrTarget === true;
  const baseRefName = session.primaryPrBaseRef?.trim() || null;
  const defaultBranchName = session.primaryPrDefaultBranch?.trim() || DEFAULT_PR_TARGET_BRANCH;
  if (!isNonDefaultTarget) {
    return {isNonDefaultTarget: false, baseRefName, defaultBranchName, label: ''};
  }
  const label = baseRefName
    ? `PR targets ${baseRefName} instead of ${defaultBranchName}`
    : `PR targets non-default branch (default: ${defaultBranchName})`;
  return {isNonDefaultTarget: true, baseRefName, defaultBranchName, label};
}

/**
 * Format primary-PR target provenance for the inspector.
 * @param session Root context session owning pull-request associations.
 * @returns A human-readable target description, or null when none is known.
 */
export function primaryPrTargetDescription(session: Session): string | null {
  const facts = primaryPrTargetOf(session);
  if (facts.isNonDefaultTarget) {
    return facts.baseRefName
      ? `${facts.baseRefName} (non-default; default: ${facts.defaultBranchName})`
      : `Non-default branch (default: ${facts.defaultBranchName})`;
  }
  return facts.baseRefName;
}
