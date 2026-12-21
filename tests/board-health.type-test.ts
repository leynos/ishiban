/** @file Compile-only checks for published health, scoped routes and replay receipts. */
import {pairedRoutes} from '../src/board-navigation';
import type {JournalChange} from '../src/board-transitions';
import type {Collector, Session} from '../src/contracts';
import {withReceipt} from '../src/source-health';

export const aggregateStates: readonly Collector['aggregateState'][] = [
  'healthy',
  'connecting',
  'degraded',
  'offline',
  // @ts-expect-error A source's phase is not an aggregate state.
  'following'
];
export const connections: readonly Collector['connectivity'][] = [
  'online',
  'offline',
  'connecting',
  // @ts-expect-error Only the aggregate can report degradation.
  'degraded'
];
export const freshness: readonly Collector['sourceFreshness'][] = [
  'current',
  'unknown',
  'stale',
  // @ts-expect-error A connection status cannot establish freshness.
  'online'
];
export const actions: Session['supportedActions'] = [
  'activity',
  'agent',
  'recency',
  'open',
  // @ts-expect-error Observation does not grant mutation capabilities.
  'cancel'
];

/**
 * Session changes can arrive with or without a timestamp.
 * @param collector Decoded source health.
 * @param session Owner of the receipt.
 * @returns A valid change in each supported form.
 */
export function receiptContract(collector: Collector, session: Session): readonly JournalChange[] {
  const frame: JournalChange = {
    kind: 'session',
    workspaceId: 'workspace',
    cursor: session.lastEventId,
    sessionId: session.sessionId,
    projection: session
  };
  const receivedAt = '2026-12-19T12:05:00Z';
  withReceipt(collector, session, receivedAt);
  withReceipt(collector, session, frame.receivedAt);
  // @ts-expect-error Journal sequence numbers cannot replace receipt timestamps.
  withReceipt(collector, session, frame.cursor);
  return [
    frame,
    {...frame, receivedAt},
    {...frame, receivedAt: undefined},
    // @ts-expect-error Receipt timestamps must be strings when present.
    {...frame, receivedAt: frame.cursor}
  ];
}

/**
 * Published navigation accepts only the two declared route kinds.
 * @param root Family context session.
 * @param tab Selected activity session.
 * @returns A pair of routes, or undefined when the opening policy rejects them.
 */
export function routeContract(root: Session, tab: Session) {
  const route = {workspace: 'workspace', externalId: 'origin'};
  pairedRoutes({...root, navigation: {...route, kind: 'lody-web'}}, tab);
  pairedRoutes(root, {...tab, navigation: {...route, kind: 'lody-native'}});
  // @ts-expect-error An arbitrary URL scheme is not a published route kind.
  pairedRoutes(root, {...tab, navigation: {...route, kind: 'https'}});
  // @ts-expect-error A session ID alone cannot establish scope or open permission.
  pairedRoutes(root, tab.sessionId);
  const pair = pairedRoutes(root, tab);
  // @ts-expect-error A denied pair has no tab to open.
  const _tab = pair.tab;
  return pair;
}
