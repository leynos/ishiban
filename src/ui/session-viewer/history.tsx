/** @file Validate and render literal visible history for one selection. */
import {Schema as S} from 'effect';
import {useState} from 'react';
import {CursorSchema, TurnSchema, type Session} from '../../contracts';
import {supportsRead} from '../../source-health';
import {useRead} from '../use-studio-read';

const Author = S.Struct({name: S.NullOr(S.String), turnId: S.NullOr(S.String)});
const Message = S.Struct({
  index: CursorSchema,
  id: S.String,
  role: S.Literals(['user', 'assistant', 'system']),
  text: S.String,
  timestamp: S.NullOr(S.Union([S.Number, S.String])),
  author: S.NullOr(Author)
});
const History = S.Struct({
  workspaceId: S.String,
  sessionId: S.String,
  revision: CursorSchema,
  total: S.NullOr(CursorSchema),
  hasMore: S.Boolean,
  entries: S.Array(Message),
  turnEvidence: S.Record(S.String, TurnSchema),
  ambiguousTurnIds: S.Array(S.String)
});
type Frame = typeof History.Type;
interface Selection {
  session: Session;
  workspaceId: string;
  isDemo: boolean;
}
/** Supply synthetic text only after the operator chooses a Demo session. */
function example({session, workspaceId}: Selection): Frame {
  return {
    workspaceId,
    sessionId: session.sessionId,
    revision: session.lastEventId,
    total: 2,
    hasMore: false,
    turnEvidence: {},
    ambiguousTurnIds: [],
    entries: [
      {
        index: 0,
        id: 'request',
        role: 'user',
        text: `Please inspect “${session.title}” on ${session.branchName ?? 'the default branch'}.`,
        timestamp: null,
        author: null
      },
      {
        index: 1,
        id: 'reply',
        role: 'assistant',
        text: 'I have prepared a verification checklist. The next step is to run the focused tests.',
        timestamp: null,
        author: null
      }
    ]
  };
}
/** Match identities and reject impossible counts before exposing message text. */
function scoped(selection: Selection, data: Frame | undefined) {
  if (selection.isDemo) return example(selection);
  if (!data || data.workspaceId !== selection.workspaceId) return;
  if (data.sessionId !== selection.session.sessionId || data.revision !== selection.session.lastEventId) return;
  if (data.entries.length > Math.min(data.total ?? 250, 250)) return;
  return data;
}
/** Keep session IDs out of path segments, including IDs containing slashes. */
function historyUrl({session, workspaceId, isDemo}: Selection, refresh: boolean) {
  if (isDemo) return '';
  const query = new URLSearchParams({workspaceId, sessionId: session.sessionId, revision: String(session.lastEventId)});
  if (refresh) query.set('refresh', '1');
  return `/api/v1/studio/history?${query.toString()}`;
}
/** Render provider times consistently with local browser preferences. */
function formatTime(value: string | number | null) {
  const date = new Date(value ?? Number.NaN);
  return Number.isNaN(date.valueOf()) ? '' : date.toLocaleString();
}
type VisibleMessage = Frame['entries'][number];
type TurnEvidence = NonNullable<Session['latestTurn']>;
/** Compare an explicit author ID with either stored turn identity. */
function matchesTurnId(turn: TurnEvidence, turnId: string): boolean {
  if (turn.userTurnId === turnId) return true;
  return turn.assistantTurnId === turnId;
}
/** Match only the provider's explicit turn ID to an observed turn identity. */
function matchingTurn(
  session: Session,
  retained: Frame['turnEvidence'],
  ambiguousIds: ReadonlySet<string>,
  turnId: string | null | undefined
): TurnEvidence | undefined {
  if (!turnId) return undefined;
  if (ambiguousIds.has(turnId)) return undefined;
  const matches = (turn: TurnEvidence) => matchesTurnId(turn, turnId);
  if (session.latestTurn && matches(session.latestTurn)) return session.latestTurn;
  const active = session.activeTurns.find(matches);
  if (active) return active;
  const historical = retained[turnId];
  if (!historical) return undefined;
  return matches(historical) ? historical : undefined;
}
/** Display only stored turn state, timing and a supplied failed-turn diagnostic. */
function TurnFacts({turn}: {turn: TurnEvidence}) {
  const facts = turn.durationMs === undefined ? ` · ${turn.state}` : ` · ${turn.state} · ${turn.durationMs / 1000} s`;
  return (
    <>
      <span className="text-xs">{facts}</span>
      {turn.state === 'failed' && turn.error && <p className="whitespace-pre-wrap">{turn.error}</p>}
    </>
  );
}
/** Render message text literally and add only directly matching turn evidence. */
function MessageCard({
  message,
  session,
  retained,
  ambiguousIds
}: {
  message: VisibleMessage;
  session: Session;
  retained: Frame['turnEvidence'];
  ambiguousIds: ReadonlySet<string>;
}) {
  const turn = matchingTurn(session, retained, ambiguousIds, message.author?.turnId);
  return (
    <article className="mb-4 border-b border-line pb-4">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <strong>{message.author?.name ?? message.role}</strong>
        <span className="text-xs">
          {message.role} · <time>{formatTime(message.timestamp)}</time>
        </span>
      </header>
      <div className="whitespace-pre-wrap leading-relaxed">{message.text}</div>
      {message.author?.turnId && <small>Turn {message.author.turnId}</small>}
      {turn && <TurnFacts turn={turn} />}
    </article>
  );
}
/** Describe how much of the conversation is loaded; some sources cannot count the rest. */
function loadedCount({entries, total, hasMore}: Frame): string {
  if (total !== null) return `${entries.length} loaded of ${total}`;
  return hasMore ? `${entries.length} loaded · older messages not shown` : `${entries.length} loaded`;
}
/** Present literal prose and allow local search across visible messages. */
function Messages({data, session}: {data: Frame; session: Session}) {
  const [query, setQuery] = useState('');
  const visible = data.entries.filter((m) => m.text.toLowerCase().includes(query.toLowerCase()));
  const ambiguousIds = new Set(data.ambiguousTurnIds);
  return (
    <>
      <input
        type="search"
        aria-label="Search messages"
        placeholder="Search messages"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <small>
        {visible.length} matches · {loadedCount(data)}
      </small>
      <div className="max-h-[65vh] overflow-auto">
        {visible.map((message) => (
          <MessageCard
            key={message.id}
            message={message}
            session={session}
            retained={data.turnEvidence}
            ambiguousIds={ambiguousIds}
          />
        ))}
        {visible.length === 0 && (
          <p>{data.entries.length === 0 ? 'This session has no visible messages.' : 'No visible messages match.'}</p>
        )}
      </div>
    </>
  );
}
/** Explain why no request is made, keeping a missing owner apart from an owner without history. */
function historyNotice(session: Session): string | undefined {
  if (supportsRead(session, 'history')) return undefined;
  if (session.providerInstance === 'unbound:')
    return 'No source is registered for this session, so its history is unknown.';
  return 'This session’s source does not offer message history.';
}
/**
 * Fetch a single conversation and retain metadata if the read fails.
 * @param selection Raw session with the expected workspace and revision.
 * @returns Visible history or a retryable notice.
 */
export function Conversation(selection: Selection) {
  const [attempt, retry] = useState(0);
  const notice = selection.isDemo ? undefined : historyNotice(selection.session);
  if (notice)
    return (
      <section>
        <h2>{selection.session.title}</h2>
        <p role="status">{notice}</p>
      </section>
    );
  return (
    <section>
      <h2>{selection.session.title}</h2>
      {!selection.isDemo && (
        <button className="btn btn-sm" type="button" onClick={() => retry((n) => n + 1)}>
          Reload messages
        </button>
      )}
      <HistoryRead key={attempt} selection={selection} refresh={attempt > 0} />
    </section>
  );
}
/** A retry remounts the request boundary even when the URL stays unchanged. */
function HistoryRead({selection, refresh}: {selection: Selection; refresh: boolean}) {
  const frame = useRead(historyUrl(selection, refresh), History);
  const data = scoped(selection, frame?.data);
  if (data) return <Messages data={data} session={selection.session} />;
  return (
    <p role="status">
      {frame ? 'History unavailable. Refresh sessions to check for changes.' : 'Loading visible history…'}
    </p>
  );
}
