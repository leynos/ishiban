/** @file Share the session mark selection contract, condition cues and pulse rendering. */
import type {ReactElement} from 'react';
import type {Session} from '../contracts';
import type {SessionFamily} from '../session-families';
import {activityOf, conditionOf, evidenceLabel, STAGE_LABELS, type SessionCondition} from './board-model';

/** Shared selection contract for table, list, and workflow-exception marks. */
export interface SessionSelectionProps {
  readonly currentGeneration: number;
  readonly selectedSessionId: string | null;
  readonly pulseRevisions: ReadonlyMap<string, number>;
  readonly onSelect: (sessionId: string, trigger?: HTMLButtonElement) => void;
  readonly onMarkNode: (sessionId: string, node: HTMLButtonElement | null) => void;
  readonly canOpenThread: (family: SessionFamily) => boolean;
  readonly onOpenThread: (family: SessionFamily) => boolean;
}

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
 * @example
 * primaryPrTargetOf(session).isNonDefaultTarget;
 */
export function primaryPrTargetOf(session: Session): PrimaryPrTargetCue {
  const isNonDefaultTarget = session.hasNonDefaultPrTarget === true;
  const baseRefName = session.primaryPrBaseRef?.trim() || null;
  const defaultBranchName = session.primaryPrDefaultBranch?.trim() || 'main';
  if (!isNonDefaultTarget) {
    return {isNonDefaultTarget: false, baseRefName, defaultBranchName, label: ''};
  }
  const label = baseRefName
    ? `PR targets ${baseRefName} instead of ${defaultBranchName}`
    : `PR targets non-default branch (default: ${defaultBranchName})`;
  return {isNonDefaultTarget: true, baseRefName, defaultBranchName, label};
}

/** Presentation facts shared by table and list marks. */
export interface SessionMarkFacts {
  readonly activity: ReturnType<typeof activityOf>;
  readonly evidence: string;
  readonly condition: SessionCondition;
  readonly prTarget: PrimaryPrTargetCue;
  readonly label: string;
}

/**
 * Derive the accessible name and visible cues for one displayed family.
 * @param repository Repository name shown before the task title.
 * @param family Grouped family whose displayed activity supplies the mark.
 * @param currentGeneration Collector generation used to label evidence freshness.
 * @returns Activity, evidence, condition, PR target cue and accessible label for the mark.
 */
export function markFacts(repository: string, family: SessionFamily, currentGeneration: number): SessionMarkFacts {
  const condition = conditionOf(family.activity);
  const prTarget = primaryPrTargetOf(family.context);
  const activity = activityOf(family.activity.state);
  const evidence = evidenceLabel(family.activity, currentGeneration);
  const conditionLabel = condition.label.length === 0 ? '' : `; ${condition.label}`;
  const targetLabel = prTarget.label.length === 0 ? '' : `; ${prTarget.label}`;
  const label = `${repository}: ${family.context.title}; ${STAGE_LABELS[family.context.stage]}; ${activity}${conditionLabel}${targetLabel}; ${evidence}`;
  return {activity, evidence, condition, prTarget, label};
}

/**
 * Render one keyed, aria-hidden pulse overlay only for a recent event.
 * @param revision Event revision that owns the pulse, or undefined when settled.
 * @returns The pulse overlay, or null when the mark has no current cue.
 */
export function UpdatePulse({revision}: {readonly revision: number | undefined}): ReactElement | null {
  return revision === undefined ? null : (
    <span
      aria-hidden="true"
      className="session-update-pulse"
      data-session-update-pulse={revision}
      key={revision}
      role="presentation"
    />
  );
}
