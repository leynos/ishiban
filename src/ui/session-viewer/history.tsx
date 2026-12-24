/** @file Validate and render literal visible history for one selection. */
import {useState} from 'react';
import type {Session} from '../../contracts';
import {supportsRead} from '../../source-health';
import {useRead} from '../use-studio-read';
import {demoHistory} from './demo-history';
import {acceptedFrame, HistorySchema, historyUrl, type HistoryFrame, type HistorySelection} from './history-frame';

/** Render provider times consistently with local browser preferences. */
function formatTime(value: string | number | null) {
  const date = new Date(value ?? Number.NaN);
  return Number.isNaN(date.valueOf()) ? '' : date.toLocaleString();
}
type VisibleMessage = HistoryFrame['entries'][number];
type TurnEvidence = NonNullable<Session['latestTurn']>;
/** Compare an explicit author ID with either stored turn identity. */
function matchesTurnId(turn: TurnEvidence, turnId: string): boolean {
  if (turn.userTurnId === turnId) return true;
  return turn.assistantTurnId === turnId;
}
/** Match only the provider's explicit turn ID to an observed turn identity. */
function matchingTurn(
  session: Session,
  retained: HistoryFrame['turnEvidence'],
  undecoratedIds: ReadonlySet<string>,
  turnId: string | null | undefined
): TurnEvidence | undefined {
  if (!turnId) return undefined;
  if (undecoratedIds.has(turnId)) return undefined;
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
  undecoratedIds
}: {
  message: VisibleMessage;
  session: Session;
  retained: HistoryFrame['turnEvidence'];
  undecoratedIds: ReadonlySet<string>;
}) {
  const turn = matchingTurn(session, retained, undecoratedIds, message.author?.turnId);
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
function loadedCount({entries, total, hasMore}: HistoryFrame): string {
  if (total !== null) return `${entries.length} loaded of ${total}`;
  return hasMore ? `${entries.length} loaded · older messages not shown` : `${entries.length} loaded`;
}
/** Present literal prose and allow local search across visible messages. */
function Messages({data, session}: {data: HistoryFrame; session: Session}) {
  const [query, setQuery] = useState('');
  const visible = data.entries.filter((m) => m.text.toLowerCase().includes(query.toLowerCase()));
  const undecoratedIds = new Set(data.undecoratedTurnIds);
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
            undecoratedIds={undecoratedIds}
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
 * @param isDemo Whether to show illustrative messages without a request.
 * @param selection Raw session with the expected workspace and revision.
 * @returns Visible history or a retryable notice.
 */
export function Conversation({isDemo, ...selection}: HistorySelection & {isDemo: boolean}) {
  const [attempt, retry] = useState(0);
  const notice = isDemo ? undefined : historyNotice(selection.session);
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
      {!isDemo && (
        <button className="btn btn-sm" type="button" onClick={() => retry((n) => n + 1)}>
          Reload messages
        </button>
      )}
      {isDemo ? (
        <Messages data={demoHistory(selection)} session={selection.session} />
      ) : (
        <HistoryRead key={attempt} selection={selection} refresh={attempt > 0} />
      )}
    </section>
  );
}
/** A retry remounts the request boundary even when the URL stays unchanged. */
function HistoryRead({selection, refresh}: {selection: HistorySelection; refresh: boolean}) {
  const frame = useRead(historyUrl(selection, refresh), HistorySchema);
  const data = acceptedFrame(selection, frame?.data);
  if (data) return <Messages data={data} session={selection.session} />;
  return (
    <p role="status">
      {frame ? 'History unavailable. Refresh sessions to check for changes.' : 'Loading visible history…'}
    </p>
  );
}
