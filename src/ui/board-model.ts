/** @file Hold pure filters and labels for the Ishiban board projection. */
import {generationFor, type GenerationScope, providerLabel} from '../source-health';
import type {Session} from '../contracts';
import type {SessionFamily} from '../session-families';
import {rebalancePanoramaBanks} from './panorama-banks';
import {primaryPullRequest, pullRequestNumber} from './pr-stack-order';

export type WorkflowStage = Session['stage'];
export type Activity = 'idle' | 'pending' | 'running' | 'waiting' | 'awaiting_background' | 'unknown';
export type ActivityFilter = 'all' | Activity;
export type Density = 'overview' | 'compact' | 'balanced' | 'roomy' | 'comfortable';
export type Presentation = 'panorama' | 'matrix' | 'list';
export interface BoardFilters {
  readonly provider?: string;
  readonly query: string;
  readonly activityFilter: ActivityFilter;
  readonly includeArchived: boolean;
}
export type ProvisionalRecency = Pick<SessionFamily, 'recencyIncomplete' | 'recencyBudgetLimited'>;

export interface RepositorySessions {
  readonly name: string;
  readonly sessions: readonly SessionFamily[];
}

export const STAGES: readonly WorkflowStage[] = [
  'planning',
  'ready',
  'building',
  'refine',
  'merged',
  'unclassified',
  'closed'
];

export const WORKFLOW_STAGES: readonly WorkflowStage[] = STAGES.slice(0, 5);

export const STAGE_LABELS: Record<WorkflowStage, string> = {
  planning: 'Planning',
  ready: 'Ready',
  building: 'Building',
  refine: 'Refine',
  merged: 'Merged',
  unclassified: 'Unclassified',
  closed: 'Closed'
};

export const STAGE_GUIDANCE: Record<WorkflowStage, string> = {
  planning: 'No pull request is associated',
  ready: 'Plan pull request is open',
  building: 'Implementation pull request is draft',
  refine: 'Pull request is ready for review',
  merged: 'Pull request is merged',
  unclassified: 'Workflow stage is not known',
  closed: 'Pull request is closed and unmerged'
};

export const ACTIVITIES: readonly Activity[] = [
  'running',
  'awaiting_background',
  'waiting',
  'pending',
  'idle',
  'unknown'
];
export const ACTIVITY_LABELS: Record<Activity, string> = {
  running: 'running',
  awaiting_background: 'idle (awaiting background task)',
  waiting: 'waiting',
  pending: 'pending',
  idle: 'idle',
  unknown: 'unknown'
};
export const ACTIVITY_KEY_LABELS: Record<Activity, string> = {
  running: 'running',
  awaiting_background: 'awaiting background',
  waiting: 'waiting',
  pending: 'pending',
  idle: 'idle',
  unknown: 'unknown'
};
const ACTIVITY_SYMBOLS: Record<Activity, string> = {
  running: '↗',
  awaiting_background: '○',
  waiting: '!',
  pending: '◷',
  idle: '·',
  unknown: '?'
};

/**
 * Return the compact glyph for a normalized runtime activity.
 * @param activity Normalized activity state.
 * @returns Single-character activity symbol shared by board marks and the key.
 * @example
 * activitySymbol('awaiting_background'); // '○'
 */
export function activitySymbol(activity: Activity): string {
  return ACTIVITY_SYMBOLS[activity];
}
export const DENSITIES: readonly Density[] = ['overview', 'compact', 'balanced', 'roomy', 'comfortable'];
export const DENSITY_LABELS: Record<Density, string> = {
  overview: 'Overview',
  compact: 'Compact',
  balanced: 'Balanced',
  roomy: 'Roomy',
  comfortable: 'Comfortable'
};
export const REPOSITORY_UNAVAILABLE = 'Repository not supplied';
export const NO_CONDITIONS_LABEL = 'None reported';
export const PROVISIONAL_RECENCY_NOTICE =
  "Tab recency is pending or unavailable. This family's selected tab is provisional.";
export const PROVISIONAL_BUDGET_NOTICE =
  'This family cannot fit within the visible tab lookup budget. Its selected tab is provisional.';

/** Independent blocked and failed-turn facts for one selected activity record. */
export interface SessionCondition {
  readonly isBlocked: boolean;
  readonly hasLastTurnFailure: boolean;
  readonly label: string;
  readonly glyph: string | null;
}

/**
 * Describe only explicit waiting activity and a supplied failed turn.
 * @param session Raw activity record selected for the family.
 * @returns The independent blocked and failed-turn facts for that record.
 * @example
 * conditionOf({...session, state: 'waiting'}).label; // 'blocked'
 */
export function conditionOf(session: Session): SessionCondition {
  const isBlocked = session.state === 'waiting';
  const hasLastTurnFailure = session.latestTurn?.state === 'failed';
  const labels: string[] = [];
  if (isBlocked) {
    labels.push('blocked');
  }
  if (hasLastTurnFailure) {
    labels.push('last known turn failed');
  }
  let glyph: string | null = null;
  if (hasLastTurnFailure) {
    glyph = '!';
  } else if (isBlocked) {
    glyph = '⌛';
  }
  return {isBlocked, hasLastTurnFailure, label: labels.join('; '), glyph};
}

/**
 * Select the provisional-selection notice for the current family facts.
 * @param recency Visible recency lookup and budget facts for one family.
 * @returns The applicable notice, or null when the selected tab is settled.
 * @example
 * provisionalSelectionNotice({recencyIncomplete: false, recencyBudgetLimited: false}); // null
 */
export function provisionalSelectionNotice(recency: ProvisionalRecency): string | null {
  if (!recency.recencyIncomplete) {
    return null;
  }
  return recency.recencyBudgetLimited ? PROVISIONAL_BUDGET_NOTICE : PROVISIONAL_RECENCY_NOTICE;
}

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
  return count > 1 ? `${name} (+${count - 1} more)` : name;
}

/**
 * Project the existing family selection into formatted tooltip facts.
 * Root context supplies task and workflow facts; the selected tab supplies
 * runtime facts. Every field stays independent and no field is inferred.
 * @param family One resolved session family with root context and selected activity.
 * @param repositoryName Repository group name, already resolved from the root context.
 * @param currentGeneration Current collector generation for evidence provenance.
 * @returns The task's heading (PR title, else session title) and labelled detail values.
 * @example
 * taskTooltipFacts(family, 'leynos/ishiban', 5).stage; // 'Refine'
 */
export function taskTooltipFacts(
  family: SessionFamily,
  repositoryName: string,
  currentGeneration: GenerationScope
): TaskTooltipFacts {
  const {context, activity} = family;
  const primary = primaryPullRequest(context);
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

/**
 * Convert a runtime activity string without changing its workflow stage.
 * @param state Upstream Lody activity state.
 * @returns A supported activity label for filtering and presentation.
 */
export function activityOf(state: string): Activity {
  const normalized = state.toLowerCase();
  return ACTIVITIES.find((activity) => activity === normalized) ?? 'unknown';
}

/**
 * Normalize public session activity after server-side background elevation.
 * @param session Public session projection with an already effective state.
 * @returns Supported activity state used across tiles, filters, and inspector.
 * @example
 * sessionActivityOf({...session, state: 'awaiting_background'}); // 'awaiting_background'
 */
export function sessionActivityOf(session: Session): Activity {
  return activityOf(session.state);
}

/**
 * Map an activity state to its semantic CSS class modifier.
 * @param activity Normalized activity value.
 * @returns Kebab-case activity class name.
 * @example
 * activityClassName('awaiting_background'); // 'activity-awaiting-background'
 */
export function activityClassName(activity: Activity): string {
  return `activity-${activity.replaceAll('_', '-')}`;
}

/**
 * Accept only known activity filters from the native select control.
 * @param value Native select value.
 * @returns A supported activity filter, or all activity.
 */
export function activityFilterOf(value: string): ActivityFilter {
  if (value === 'all') {
    return 'all';
  }
  return ACTIVITIES.find((activity) => activity === value) ?? 'all';
}

/**
 * Accept only a named mark density from the native select control.
 * @param value Native select value.
 * @returns One exact density option, or Overview for unknown values.
 */
export function densityOf(value: string): Density {
  return DENSITIES.find((density) => density === value) ?? 'overview';
}

/**
 * Describe durable evidence separately from collector connection health.
 * @param session Session projection from the API.
 * @param currentGeneration Current collector generation.
 * @returns An explicit evidence provenance label.
 */
export function evidenceLabel(session: Session, currentGeneration: GenerationScope): string {
  if (session.activitySource) {
    return {
      lazy: 'Read on demand; not journalled',
      collector: 'Collector enrichment; journalled'
    }[session.activitySource];
  }
  if (session.source === 'demo') {
    return 'Synthetic demo record';
  }
  if (session.source === 'metadata' && session.lastEvidenceGeneration !== null) {
    return `Carried forward from generation ${session.lastEvidenceGeneration}; metadata refresh`;
  }
  if (session.source === 'metadata') {
    return 'Metadata only';
  }
  return durableEvidenceLabel(session, currentGeneration);
}

/** Use only the generation of the source that published this evidence. */
function durableEvidenceLabel(session: Session, currentGeneration: GenerationScope): string {
  if (session.lastEvidenceGeneration === null) {
    return 'No durable evidence recorded';
  }
  const generation = generationFor(currentGeneration, session);
  if (generation === undefined) {
    return `Durable evidence from generation ${session.lastEvidenceGeneration}; current generation unavailable`;
  }
  if (session.lastEvidenceGeneration !== generation) {
    return `Carried forward from generation ${session.lastEvidenceGeneration}`;
  }
  return `Durable evidence in generation ${session.lastEvidenceGeneration}; ${session.freshness}`;
}

/** Search only the session's supplied repository, title, and branch values. */
function matchesSearch(family: SessionFamily, searchTerm: string): boolean {
  if (searchTerm.length === 0) {
    return true;
  }
  const searchableText = [
    family.context.repoFullName,
    family.context.branchName,
    ...family.members.flatMap((member) => [member.sessionId, member.title])
  ]
    .filter((value): value is string => value !== null)
    .join(' ')
    .toLocaleLowerCase('en-GB');
  return searchableText.includes(searchTerm);
}

/** Check one session against search, activity, and archive controls. */
function sessionMatchesFilters(family: SessionFamily, filters: BoardFilters): boolean {
  // Archiving the root is a task-level choice even if a child's catalogue flag lags.
  if (!filters.includeArchived && family.context.archived) {
    return false;
  }
  if (!filters.includeArchived && family.members.every((member) => member.removed)) {
    return false;
  }
  if (filters.activityFilter !== 'all' && sessionActivityOf(family.activity) !== filters.activityFilter) {
    return false;
  }
  return matchesSearch(family, filters.query);
}

/**
 * Keep sessions matching search, activity, and archive controls.
 * @param sessions Session projections to filter.
 * @param filters Optional root provider, search, activity and archive controls.
 * @returns A new array of sessions matching all selected controls.
 */
export function filterSessions(sessions: readonly SessionFamily[], filters: BoardFilters): SessionFamily[] {
  const normalized = {...filters, query: filters.query.trim().toLocaleLowerCase('en-GB')};
  const selected = filters.provider;
  const owned = selected ? sessions.filter((family) => providerLabel(family.context) === selected) : sessions;
  return owned.filter((family) => sessionMatchesFilters(family, normalized));
}

/**
 * Group sessions by repository without deriving an association from the title.
 * @param sessions Visible session projections.
 * @returns Sorted repository groups, including a group for missing associations.
 */
export function groupByRepository(sessions: readonly SessionFamily[]): RepositorySessions[] {
  const groups = new Map<string, SessionFamily[]>();
  for (const session of sessions) {
    const name = session.context.repoFullName ?? REPOSITORY_UNAVAILABLE;
    const current = groups.get(name);
    if (current === undefined) {
      groups.set(name, [session]);
    } else {
      current.push(session);
    }
  }
  return [...groups.entries()]
    .map(([name, groupedSessions]) => ({name, sessions: groupedSessions}))
    .toSorted((left, right) => left.name.localeCompare(right.name));
}

/**
 * Divide panorama rows into up to three tile-row-balanced banks, or keep matrix mode continuous.
 * @param repositories Sorted repository rows.
 * @param presentation Current board presentation.
 * @returns Repository banks to render in order.
 */
export function createBanks(
  repositories: readonly RepositorySessions[],
  presentation: Presentation
): RepositorySessions[][] {
  if (presentation === 'matrix') {
    return [[...repositories]];
  }
  return rebalancePanoramaBanks(repositories);
}

/**
 * Count sessions assigned to the supplied backend workflow stage.
 * @param sessions Visible sessions.
 * @param stage Explicit workflow stage.
 * @returns Number of sessions assigned to that stage.
 */
export function countStage(sessions: readonly SessionFamily[], stage: WorkflowStage): number {
  return sessions.filter((session) => session.context.stage === stage).length;
}

/**
 * Format active background-task source labels for the inspector.
 * @param session Session whose background activity is being inspected.
 * @returns Human-readable sources, a generic active label, or null when inactive.
 * @example backgroundWorkDescription({...session, hasBackgroundTask: true, backgroundTaskSources: []})
 * // 'Active background task'
 */
export function backgroundWorkDescription(session: Session): string | null {
  if (session.hasBackgroundTask !== true && session.state !== 'awaiting_background') return null;
  const sources = session.backgroundTaskSources ?? [];
  return sources.length > 0
    ? sources.map((source) => source.replaceAll('_', ' ')).join(', ')
    : 'Active background task';
}
