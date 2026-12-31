/** @file Project one session family into the labelled facts that its task tooltip shows. */
import type {Session} from '../contracts';
import type {SessionFamily} from '../session-families';
import type {GenerationScope} from '../source-health';
import {
  type Activity,
  conditionOf,
  evidenceLabel,
  provisionalSelectionNotice,
  sessionActivityOf,
  STAGE_LABELS
} from './board-model';
import {primaryPullRequest, pullRequestNumber, type PrStackFacts} from './pr-stack-order';

/** Structured task facts offered by a formatted tooltip. */
export interface TaskTooltipFacts {
  /** The primary PR's title when supplied, otherwise the session title. */
  readonly title: string;
  /** Whether `title` came from the primary PR rather than the session. */
  readonly isPullRequestTitle: boolean;
  readonly repository: string;
  readonly branch: string;
  readonly pullRequest: string;
  readonly stage: string;
  readonly activity: Activity;
  readonly condition: string;
  readonly evidence: string;
  readonly provisionalNotice: string | null;
}

/** Tooltip value when the collector supplied no branch for the task. */
export const BRANCH_UNAVAILABLE = 'Branch not supplied';

/** Tooltip value when no pull request is associated with the task. */
export const NO_PULL_REQUEST = 'No pull request';

/** Name the primary PR by number, noting how many further PRs the task carries. */
function pullRequestLabel(primary: Session['pullRequests'][number] | undefined, count: number): string {
  if (primary === undefined) return NO_PULL_REQUEST;
  const number = pullRequestNumber(primary.url);
  const name = number === null ? 'Number not supplied' : `#${number}`;
  if (primary.inferredFrom) return `${name} (inferred from branch)`;
  return count > 1 ? `${name} (+${count - 1} more)` : name;
}

/**
 * Project the existing family selection into formatted tooltip facts.
 * Root context supplies task and workflow facts; the selected tab supplies
 * runtime facts. Every field stays independent and no field is inferred.
 * @param family One resolved session family with root context and selected activity.
 * @param repositoryName Repository group name, already resolved from the root context.
 * @param currentGeneration Current collector generation for evidence provenance.
 * @param stack Validated branch facts while this task is inspected.
 * @returns The task's heading (PR title, else session title) and labelled detail values.
 * @example
 * taskTooltipFacts(family, 'leynos/ishiban', 5).stage; // 'Refine'
 */
export function taskTooltipFacts(
  family: SessionFamily,
  repositoryName: string,
  currentGeneration: GenerationScope,
  stack?: Readonly<Record<string, PrStackFacts>>
): TaskTooltipFacts {
  const {context, activity} = family;
  const primary = primaryPullRequest(context, stack);
  const prTitle = primary?.title?.trim();
  return {
    title: prTitle || context.title,
    isPullRequestTitle: Boolean(prTitle),
    repository: repositoryName,
    branch: context.branchName?.trim() || BRANCH_UNAVAILABLE,
    pullRequest: pullRequestLabel(primary, context.pullRequests.length),
    stage: STAGE_LABELS[context.stage],
    activity: sessionActivityOf(activity),
    condition: conditionOf(activity).label,
    evidence: evidenceLabel(activity, currentGeneration),
    provisionalNotice: provisionalSelectionNotice(family)
  };
}
