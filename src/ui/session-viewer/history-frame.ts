/** @file Decide which history request to send and which reply to accept. */
import {Schema as S} from 'effect';
import {CursorSchema, TurnSchema, type Session} from '../../contracts';

const Author = S.Struct({name: S.NullOr(S.String), turnId: S.NullOr(S.String)});
const Message = S.Struct({
  index: CursorSchema,
  id: S.String,
  role: S.Literals(['user', 'assistant', 'system']),
  text: S.String,
  timestamp: S.NullOr(S.Union([S.Number, S.String])),
  author: S.NullOr(Author)
});
/** One reply from the history route, before it is matched to a selection. */
export const HistorySchema = S.Struct({
  workspaceId: S.String,
  sessionId: S.String,
  revision: CursorSchema,
  total: S.NullOr(CursorSchema),
  hasMore: S.Boolean,
  entries: S.Array(Message),
  turnEvidence: S.Record(S.String, TurnSchema),
  undecoratedTurnIds: S.Array(S.String)
});
/** A decoded history reply. */
export type HistoryFrame = typeof HistorySchema.Type;
/** One session in the workspace that the operator is viewing. */
export interface HistorySelection {
  session: Session;
  workspaceId: string;
}

/**
 * Match identities and reject impossible counts before exposing message text.
 * @param selection Session and workspace that the operator chose.
 * @param data Decoded reply, or nothing while it is unavailable.
 * @returns The reply only when it belongs to this exact selection.
 */
export function acceptedFrame(selection: HistorySelection, data: HistoryFrame | undefined): HistoryFrame | undefined {
  if (!data || data.workspaceId !== selection.workspaceId) return;
  if (data.sessionId !== selection.session.sessionId || data.revision !== selection.session.lastEventId) return;
  if (data.entries.length > Math.min(data.total ?? 250, 250)) return;
  return data;
}

/**
 * Keep session IDs out of path segments, including IDs containing slashes.
 * @param session Session whose ID and revision the route checks.
 * @param workspaceId Workspace that the board shows.
 * @param refresh Whether to bypass the worker's short cache.
 * @returns The history route for this exact board revision.
 */
export function historyUrl({session, workspaceId}: HistorySelection, refresh: boolean): string {
  const query = new URLSearchParams({workspaceId, sessionId: session.sessionId, revision: String(session.lastEventId)});
  if (refresh) query.set('refresh', '1');
  return `/api/v1/studio/history?${query.toString()}`;
}
