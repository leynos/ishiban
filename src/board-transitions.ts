/** @file Apply decoded journal facts and local evidence without browser dependencies. */
import {withReceipt} from './source-health';
import type {Collector, Session, Snapshot} from './contracts';

export type JournalChange = {readonly workspaceId: string; readonly cursor: number} & (
  | {
      readonly kind: 'session';
      readonly receivedAt?: string | undefined;
      readonly sessionId: string;
      readonly projection: Session;
    }
  | {readonly kind: 'collector'; readonly projection: Collector}
);

export type JournalRejection = 'workspace_mismatch' | 'invalid_cursor' | 'invalid_identity' | 'session_event_mismatch';
export type JournalResult =
  | {readonly ok: true; readonly snapshot: Snapshot}
  | {readonly ok: false; readonly reason: JournalRejection};

/** Reject invalid identities even on duplicate frames; only valid replays are idempotent. */
function invalidFrame(change: JournalChange): JournalRejection | undefined {
  if (!Number.isSafeInteger(change.cursor) || change.cursor < 0) return 'invalid_cursor';
  if (change.kind === 'session' && change.sessionId !== change.projection.sessionId) return 'invalid_identity';
  return undefined;
}

/**
 * Apply an ordered fact, retaining the same snapshot on duplicate replay.
 * @param snapshot Current workspace projection.
 * @param change Decoded fact with its independently supplied identity.
 * @returns An accepted view or a bounded reason to request a fresh baseline.
 * @example advanceJournal(snapshot, foreignChange).ok // false
 */
export function advanceJournal(snapshot: Snapshot | undefined, change: JournalChange): JournalResult {
  if (snapshot?.workspaceId !== change.workspaceId) return {ok: false, reason: 'workspace_mismatch'};
  const reason = invalidFrame(change);
  if (reason) return {ok: false, reason};
  if (change.cursor <= snapshot.cursor) return {ok: true, snapshot};
  return applyNewProjection(snapshot, change);
}

/** Match a new session revision to its journal position after duplicate replay is excluded. */
function applyNewProjection(snapshot: Snapshot, change: JournalChange): JournalResult {
  const {cursor} = change;
  if (change.kind === 'collector') return {ok: true, snapshot: {...snapshot, cursor, collector: change.projection}};
  if (change.projection.lastEventId !== cursor) return {ok: false, reason: 'session_event_mismatch'};
  return {
    ok: true,
    snapshot: {
      ...snapshot,
      cursor,
      collector: withReceipt(snapshot.collector, change.projection, change.receivedAt),
      sessions: replaceSession(snapshot.sessions, change.projection)
    }
  };
}

/** Resolve both transfer notices and successful reads against one unknown revision. */
function pendingSession(snapshot: Snapshot, sessionId: string, revision: number): Session | undefined {
  const session = snapshot.sessions.find((item) => item.sessionId === sessionId);
  if (session?.state !== 'unknown') return undefined;
  return session.lastEventId === revision ? session : undefined;
}

export interface ActivityNoticeUpdate {
  readonly workspaceId: string;
  readonly sessionId: string;
  readonly revision: number;
  readonly message: string;
}

/**
 * Apply ephemeral activity only to a matching unknown revision; for example, reject a late response.
 * @param snapshot Current board, when available.
 * @param workspaceId Current response workspace.
 * @param session Resolved activity for the requested revision.
 * @returns The enriched view, or undefined for foreign or stale evidence.
 */
export function withActivity(
  snapshot: Snapshot | undefined,
  workspaceId: string,
  session: Session
): Snapshot | undefined {
  if (snapshot?.workspaceId !== workspaceId) return undefined;
  const previous = pendingSession(snapshot, session.sessionId, session.lastEventId);
  if (!previous) return undefined;
  if (session.state === 'unknown') return undefined;
  return {
    ...snapshot,
    sessions: replaceSession(snapshot.sessions, {
      ...session,
      providerInstance: previous.providerInstance,
      isPrimarySource: previous.isPrimarySource,
      supportedActions: previous.supportedActions,
      navigation: previous.navigation,
      activitySource: 'lazy'
    })
  };
}

/**
 * Attach a local transfer notice only to the unresolved revision that requested it.
 * @param snapshot Current board, when available.
 * @param update Notice bound to a session and its unresolved revision.
 * @returns The updated view, or undefined for an obsolete notice.
 */
export function withActivityNotice(snapshot: Snapshot | undefined, update: ActivityNoticeUpdate): Snapshot | undefined {
  if (snapshot?.workspaceId !== update.workspaceId) return undefined;
  const session = pendingSession(snapshot, update.sessionId, update.revision);
  if (!session) return undefined;
  return {
    ...snapshot,
    sessions: replaceSession(snapshot.sessions, {...session, activityNotice: update.message})
  };
}

/** Decide whether an unknown real refresh may inherit local activity; e.g., reject a newer execution watermark. */
function shouldCarryActivity(previous: Session | undefined, next: Session): previous is Session {
  if (!previous) return false;
  if (previous.activitySource !== 'lazy') return false;
  return isContinuingUnknownActivity(previous, next);
}

/** Share the execution boundary used by runtime evidence and transfer notices. */
function isContinuingUnknownActivity(previous: Session, next: Session): boolean {
  if (next.state !== 'unknown') return false;
  if (next.removed) return false;
  if (next.source === 'demo') return false;
  return (next.lastActivityEventId ?? 0) <= (previous.lastActivityEventId ?? 0);
}

/** Keep a transfer notice through metadata-only refreshes; an execution watermark clears it. */
function retainedActivityNotice(previous: Session | undefined, next: Session): string | undefined {
  const message = previous?.activityNotice;
  if (!message) return undefined;
  if (!isContinuingUnknownActivity(previous, next)) return undefined;
  return message;
}

/** Preserve last-read activity through real unknowns; for example, keep a failed mark on reconnect. */
function retainedActivityState(previous: Session, next: Session): Session['state'] {
  if (previous.state !== 'idle' && previous.state !== 'awaiting_background') return previous.state;
  return next.hasBackgroundTask === true ? 'awaiting_background' : 'idle';
}

/** Preserve last-read activity through real unknowns; for example, keep a failed mark on reconnect. */
function carryActivity(previous: Session | undefined, next: Session): Session {
  if (!shouldCarryActivity(previous, next)) {
    const message = retainedActivityNotice(previous, next);
    return message === undefined ? next : {...next, activityNotice: message};
  }
  return {
    ...next,
    state: retainedActivityState(previous, next),
    latestTurn: previous.latestTurn,
    activeTurns: previous.activeTurns,
    activeTurnCount: previous.activeTurnCount,
    activeTurnsTruncated: previous.activeTurnsTruncated,
    activeTurnsRevision: previous.activeTurnsRevision,
    lastObservedAt: previous.lastObservedAt,
    source: previous.source,
    freshness: previous.freshness,
    lastActivityEventId: next.lastActivityEventId ?? previous.lastActivityEventId,
    activitySource: 'lazy'
  };
}

/**
 * Retain browser-local reads in the same workspace; for example, a collector refresh is not new execution evidence.
 * @param previous Previous board snapshot, when available.
 * @param next New authoritative snapshot.
 * @returns The replacement with still-current local evidence.
 */
export function retainActivity(previous: Snapshot | undefined, next: Snapshot): Snapshot {
  if (previous?.workspaceId !== next.workspaceId) return next;
  const sessions = new Map(previous.sessions.map((session) => [session.sessionId, session]));
  return {...next, sessions: next.sessions.map((session) => carryActivity(sessions.get(session.sessionId), session))};
}

/** End of string sorts before every scalar, including U+0000. */
function scalarAt(text: string, offset: number): number {
  return text.codePointAt(offset) ?? -1;
}

/** Match SQLite UTF-8 binary ordering, including supplementary characters that UTF-16 sorts before U+E000. */
function precedes(left: string, right: string): boolean {
  let offset = 0;
  for (const character of left) {
    const a = scalarAt(character, 0);
    const b = scalarAt(right, offset);
    if (a !== b) return a < b;
    offset += character.length;
  }
  return offset < right.length;
}

/** Keep existing rows in place and insert discoveries in the same order as a fresh snapshot. */
function replaceSession(sessions: readonly Session[], next: Session): readonly Session[] {
  const index = sessions.findIndex((session) => session.sessionId === next.sessionId);
  if (index !== -1) return sessions.with(index, carryActivity(sessions[index], next));
  const successor = sessions.findIndex((session) => precedes(next.sessionId, session.sessionId));
  return sessions.toSpliced(successor === -1 ? sessions.length : successor, 0, next);
}
