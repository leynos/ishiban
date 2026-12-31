/** @file Derive quiet baselines and expiring cues for ui/session-updates.ts from committed facts. */
import type {Session, Snapshot} from './contracts';
import {sourceFor} from './source-health';

const PULSE_LIFETIME_MS = 900;
const QUIET_STARTUP_STATES = new Set(['connecting', 'catalogue_ready']);

export interface PulseCue {
  readonly revision: number;
  readonly expiresAt: number;
}

type TurnFact = NonNullable<Session['latestTurn']>;
type PullRequestFact = Session['pullRequests'][number];

interface ActiveTurnSummary {
  readonly count: number;
  readonly isTruncated: boolean;
  readonly revision: string;
}

/**
 * Keep cues until their display deadline.
 * @param cues Previously scheduled cues.
 * @param now Current time in milliseconds.
 * @returns Only cues with time left, for example none at the final deadline.
 */
export function unexpiredCues(cues: ReadonlyMap<string, PulseCue>, now: number): Map<string, PulseCue> {
  return new Map([...cues].filter(([, cue]) => cue.expiresAt > now));
}

/** Compare unordered facts; for example, reordered pull requests remain equivalent. */
function sameUnorderedFacts<Item>(
  previous: readonly Item[],
  current: readonly Item[],
  keyOf: (item: Item) => string
): boolean {
  if (previous.length !== current.length) return false;
  const previousKeys = previous.map((item) => keyOf(item)).toSorted();
  const currentKeys = current.map((item) => keyOf(item)).toSorted();
  return previousKeys.every((key, index) => key === currentKeys[index]);
}

/** Encode the user-visible turn facts; for example, omit timing and provenance fields. */
function turnFactKey(turn: TurnFact): string {
  return JSON.stringify([turn.userTurnId, turn.state, turn.error ?? null]);
}

/** Encode the user-visible pull-request facts; for example, preserve URL association. */
function pullRequestFactKey(pullRequest: PullRequestFact): string {
  return JSON.stringify([
    pullRequest.url,
    pullRequest.title,
    pullRequest.status,
    pullRequest.baseRefName ?? null,
    pullRequest.defaultBranchName ?? null,
    pullRequest.hasCodeRabbitReview ?? false,
    pullRequest.inferredFrom ?? null
  ]);
}

/** Compare latest-turn outcome fields without object-identity noise. */
function sameLatestTurn(previous: TurnFact | null, current: TurnFact | null): boolean {
  if (previous === null) return current === null;
  if (current === null) return false;
  return turnFactKey(previous) === turnFactKey(current);
}

/** Read a complete full-set summary; for legacy frames, return no summary. */
function activeTurnSummary(session: Session): ActiveTurnSummary | undefined {
  if (session.activeTurnCount === undefined) return undefined;
  if (session.activeTurnsTruncated === undefined) return undefined;
  if (session.activeTurnsRevision === undefined) return undefined;
  return {
    count: session.activeTurnCount,
    isTruncated: session.activeTurnsTruncated,
    revision: session.activeTurnsRevision
  };
}

/** Compare the full active set when summaries exist; for old frames, compare the preview. */
function sameActiveTurnSummary(previous: Session, current: Session): boolean {
  const previousSummary = activeTurnSummary(previous);
  const currentSummary = activeTurnSummary(current);
  if (previousSummary === undefined || currentSummary === undefined) {
    return sameUnorderedFacts(previous.activeTurns, current.activeTurns, turnFactKey);
  }
  return (
    previousSummary.count === currentSummary.count &&
    previousSummary.isTruncated === currentSummary.isTruncated &&
    previousSummary.revision === currentSummary.revision
  );
}

/** Compare fields that identify the session's visible title, repository and branch. */
function sameBoardMetadata(previous: Session, current: Session): boolean {
  return (
    previous.title === current.title &&
    previous.repoFullName === current.repoFullName &&
    previous.branchName === current.branchName
  );
}

/** Encode primary PR target provenance without object-identity noise. */
function primaryPrTargetKey(session: Session): string {
  return JSON.stringify([
    session.hasNonDefaultPrTarget ?? false,
    session.primaryPrBaseRef ?? null,
    session.primaryPrDefaultBranch ?? null,
    session.hasCodeRabbitReview ?? false
  ]);
}

/** Compare workflow state that explains where the session belongs on the board. */
function sameWorkflowMetadata(previous: Session, current: Session): boolean {
  return (
    previous.stage === current.stage &&
    previous.stageReason === current.stageReason &&
    previous.archived === current.archived &&
    previous.removed === current.removed &&
    primaryPrTargetKey(previous) === primaryPrTargetKey(current)
  );
}

/** Compare fields that describe the session's board and inspector metadata. */
function sameSessionMetadata(previous: Session, current: Session): boolean {
  return (
    sameBoardMetadata(previous, current) &&
    sameWorkflowMetadata(previous, current) &&
    sameUnorderedFacts(previous.pullRequests, current.pullRequests, pullRequestFactKey)
  );
}

/** Compare journalled background provenance independently of lazy runtime. */
function sameBackgroundTask(previous: Session, current: Session): boolean {
  return (
    previous.hasBackgroundTask === current.hasBackgroundTask &&
    sameUnorderedFacts(previous.backgroundTaskSources ?? [], current.backgroundTaskSources ?? [], (source) => source)
  );
}

/** Compare execution state while ignoring observation timestamps and source labels. */
function sameRuntime(previous: Session, current: Session): boolean {
  return (
    previous.state === current.state &&
    sameLatestTurn(previous.latestTurn, current.latestTurn) &&
    sameActiveTurnSummary(previous, current)
  );
}

/** Detect a meaningful new-revision change; for example, ignore metadata generation alone. */
function hasMeaningfulChange(previous: Session, current: Session): boolean {
  if (previous === current) return false;
  if (sameSessionMetadata(previous, current)) {
    if (!sameBackgroundTask(previous, current)) return true;
    if (current.activitySource === 'lazy' || current.activitySource === 'collector') return false;
    return !sameRuntime(previous, current);
  }
  return true;
}

/** Startup replay and generation transitions establish a quiet semantic baseline. */
function shouldResetBaseline(previous: Snapshot, current: Snapshot, session: Session): boolean {
  const before = sourceFor(previous.collector, session);
  const after = sourceFor(current.collector, session);
  if (!before || !after) return true;
  return (
    QUIET_STARTUP_STATES.has(before.state) ||
    QUIET_STARTUP_STATES.has(after.state) ||
    before.generation !== after.generation
  );
}

/** Apply one session's revision outcome; for example, preserve a cue for timestamp-only refreshes. */
function recordSessionCue(
  session: Session,
  previousSession: Session | undefined,
  cues: Map<string, PulseCue>,
  now: number
): void {
  if (previousSession === undefined) {
    cues.set(session.sessionId, {revision: session.lastEventId, expiresAt: now + PULSE_LIFETIME_MS});
    return;
  }
  const isUnchangedRevision = previousSession.lastEventId === session.lastEventId;
  if (session.activitySource === 'lazy' && isUnchangedRevision) {
    cues.delete(session.sessionId);
    return;
  }
  if (isUnchangedRevision || !hasMeaningfulChange(previousSession, session)) return;
  cues.set(session.sessionId, {revision: session.lastEventId, expiresAt: now + PULSE_LIFETIME_MS});
}

/**
 * Record new sessions and semantically changed event revisions after a committed snapshot.
 * @param previous Prior board projection.
 * @param current Latest board projection in the same workspace and mode.
 * @param existing Active cues retained by the caller.
 * @param now Current time in milliseconds supplied by the view.
 * @returns Cues for meaningful updates, omitting quiet enrichment and restart replay.
 * @example cuesForSnapshot(before, enriched, new Map(), 0).size // 0
 */
export function cuesForSnapshot(
  previous: Snapshot,
  current: Snapshot,
  existing: ReadonlyMap<string, PulseCue>,
  now: number
): Map<string, PulseCue> {
  const previousSessions = new Map(previous.sessions.map((session) => [session.sessionId, session]));
  const cues = unexpiredCues(existing, now);
  for (const session of current.sessions) {
    if (shouldResetBaseline(previous, current, session)) {
      cues.delete(session.sessionId);
      continue;
    }
    recordSessionCue(session, previousSessions.get(session.sessionId), cues, now);
  }
  return cues;
}
