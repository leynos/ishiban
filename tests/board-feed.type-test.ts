/** @file Compile-only contracts for board transports, journal frames and filters. */
import type {BoardFeed, BoardReceiver, BoardStore} from '../src/board-feed';
import type {JournalChange, JournalRejection, JournalResult} from '../src/board-transitions';
import type {Collector, Session, Snapshot} from '../src/contracts';
import type {BoardFilters} from '../src/ui/board-model';

/**
 * A transport can replace the baseline and deliver frames, but cannot act as a UI consumer.
 * @param receiver The callbacks exposed to a transport.
 * @param snapshot A complete replacement baseline.
 * @param session Session supplied to an on-demand activity callback.
 * @param listener A valid store listener.
 */
export function receiverContract(
  receiver: BoardReceiver,
  snapshot: Snapshot,
  session: Session,
  listener: Parameters<BoardStore['subscribe']>[0]
): void {
  const {workspaceId} = snapshot;
  receiver.beginSnapshot?.();
  receiver.replace(snapshot);
  receiver.status('connected');
  receiver.streamAnnotation({workspaceId, taskId: 'task', annotation: null, revision: 1});
  receiver.annotationBaseline(workspaceId, {}, 1);

  // @ts-expect-error Subscriptions belong to the board view.
  receiver.subscribe(listener);
  // @ts-expect-error Only store consumers may read the snapshot.
  receiver.getSnapshot();
  // @ts-expect-error On-demand activity is independent of transport delivery.
  receiver.activity(workspaceId, session);
  // @ts-expect-error A transport cannot issue local activity notices.
  receiver.activityNotice({workspaceId, sessionId: session.sessionId, revision: 1, message: 'pending'});
  // @ts-expect-error Annotation responses are separate from streamed annotations.
  receiver.annotation(workspaceId, 'task', null);
}

/**
 * Require both baseline and journal delivery while allowing the optional snapshot signal to be absent.
 * @param feed Subscription under test.
 * @param receiver Complete receiver from which to omit individual callbacks.
 */
export function subscriptionContract(feed: BoardFeed, receiver: BoardReceiver): void {
  const {beginSnapshot: _beginSnapshot, ...required} = receiver;
  const stop: () => void = feed(required);
  stop();
  const {replace: _replace, ...withoutReplace} = receiver;
  const {journal: _journal, ...withoutJournal} = receiver;
  // @ts-expect-error Each feed must be able to replace the snapshot.
  feed(withoutReplace);
  // @ts-expect-error A receiver without journal handling cannot accept replay.
  feed(withoutJournal);
}

/**
 * Pair each journal kind with its own projection and identity.
 * @param receiver An active journal consumer.
 * @param session Session projection at the current cursor.
 * @param collector Workspace health projection.
 * @returns The result of applying the session frame.
 */
export function journalContract(receiver: BoardReceiver, session: Session, collector: Collector): JournalResult {
  const frame = {workspaceId: 'workspace', cursor: session.lastEventId};
  const sessionChange: JournalChange = {...frame, kind: 'session', sessionId: session.sessionId, projection: session};
  const healthChange: JournalChange = {...frame, kind: 'collector', projection: collector};
  receiver.journal(healthChange);
  // @ts-expect-error A session event must carry its own session identity.
  receiver.journal({...frame, kind: 'session', projection: session});
  // @ts-expect-error A collector frame cannot publish a session projection.
  receiver.journal({...frame, kind: 'collector', projection: session});
  // @ts-expect-error A session frame cannot publish collector health.
  receiver.journal({...frame, kind: 'session', sessionId: session.sessionId, projection: collector});
  return receiver.journal(sessionChange);
}

/**
 * Filter changes replace a value instead of mutating an existing view.
 * @param filters Current readonly filter selection.
 * @returns A replacement with a fresh query.
 */
export function filterContract(filters: BoardFilters): BoardFilters {
  // @ts-expect-error The search query is readonly.
  filters.query = 'search';
  // @ts-expect-error The activity filter is readonly.
  filters.activityFilter = 'all';
  // @ts-expect-error Archive visibility is readonly.
  filters.includeArchived = true;
  // @ts-expect-error Selecting another provider requires a fresh filter value.
  filters.provider = 'peer';
  return {...filters, query: 'search'};
}

/**
 * A failed journal change offers a recovery reason without a replacement snapshot.
 * @param result Typed acceptance or rejection from the board store.
 * @returns The accepted snapshot or the bounded reason for recovery.
 */
export function resultContract(result: JournalResult): Snapshot | JournalRejection {
  if (result.ok) {
    // @ts-expect-error Accepted changes have no rejection reason.
    const _reason = result.reason;
    return result.snapshot;
  }
  // @ts-expect-error Rejected changes cannot supply a new baseline.
  const _snapshot = result.snapshot;
  return result.reason;
}
