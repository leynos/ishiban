/** @file Verify lazy activity survives metadata refreshes but not new evidence or workspaces. */
import {expect, it} from 'bun:test';
import {Schema} from 'effect';
import {SessionSchema, SnapshotSchema, type Session, type Snapshot} from '../src/contracts';
import {createBoardStore, type BoardStore} from '../src/board-feed';
import {sessionActivityOf} from '../src/ui/board-model';
import {createBoardSnapshot, firstSession, unknownRuntime} from './board-fixtures';

interface LazyScenario {
  readonly store: BoardStore;
  readonly snapshot: Snapshot;
  readonly session: Session;
}

/** Install one unresolved metadata record and enrich it through the real store path. */
function createLazyScenario(): LazyScenario {
  const base = createBoardSnapshot();
  const template = firstSession(base);
  const metadataSession: Session = {
    ...template,
    sessionId: 'retention-session',
    title: 'Before activity lookup',
    state: 'unknown',
    source: 'metadata',
    freshness: 'unavailable',
    lastEventId: 40,
    lastActivityEventId: 12,
    latestTurn: null,
    activeTurns: [],
    activeTurnCount: 0,
    activeTurnsTruncated: false,
    activeTurnsRevision: '0'.repeat(64),
    lastObservedAt: null
  };
  const snapshot: Snapshot = {
    ...base,
    workspaceId: 'retention-workspace',
    cursor: 700,
    collector: {...base.collector, state: 'connected'},
    sessions: [metadataSession, ...base.sessions.slice(1)]
  };
  const store = createBoardStore(() => {});
  store.replace(snapshot);
  store.activity(snapshot.workspaceId, {
    ...metadataSession,
    state: 'idle',
    source: 'persisted',
    freshness: 'synced',
    latestTurn: {userTurnId: 'lazy-turn', state: 'failed', error: 'retained failure'},
    activeTurns: [{userTurnId: 'lazy-active', state: 'waiting'}],
    activeTurnCount: 1,
    activeTurnsTruncated: false,
    activeTurnsRevision: '1'.repeat(64),
    lastObservedAt: 1234
  });
  const enriched = store.getSnapshot().snapshot;
  const session = enriched?.sessions.find((item) => item.sessionId === metadataSession.sessionId);
  if (!enriched || !session) throw new Error('The activity lookup must enrich its matching session.');
  return {store, snapshot: enriched, session};
}

/** Build a newer collector projection with deliberately unknown activity. */
function metadataRefresh(session: Session, lastEventId: number): Session {
  return {
    ...session,
    title: 'Refreshed metadata title',
    ...unknownRuntime('2'.repeat(64)),
    lastObservedAt: null,
    archived: true,
    stage: 'building',
    stageReason: 'Metadata refresh classified an open draft pull request.',
    pullRequests: [{url: 'https://github.com/acme/repo/pull/42', title: 'Implement work', status: 'open'}],
    lastMetadataGeneration: 9,
    lastActivityEventId: session.lastActivityEventId,
    activitySource: undefined,
    lastEventId
  };
}

/** Check retained runtime evidence and fields owned by the newer metadata record. */
function expectMetadataCarry(actual: Session | undefined, incoming: Session, retained: Session): void {
  expect(actual).toMatchObject({
    state: retained.state,
    latestTurn: retained.latestTurn,
    activeTurns: retained.activeTurns,
    activeTurnCount: retained.activeTurnCount,
    activeTurnsTruncated: retained.activeTurnsTruncated,
    activeTurnsRevision: retained.activeTurnsRevision,
    source: retained.source,
    freshness: retained.freshness,
    lastObservedAt: retained.lastObservedAt,
    activitySource: 'lazy',
    title: incoming.title,
    pullRequests: incoming.pullRequests,
    stage: incoming.stage,
    stageReason: incoming.stageReason,
    archived: incoming.archived,
    lastMetadataGeneration: incoming.lastMetadataGeneration,
    lastEventId: incoming.lastEventId
  });
}

it('carries lazy runtime fields across a newer metadata event and accepts its revision', () => {
  const scenario = createLazyScenario();
  const incoming = metadataRefresh(scenario.session, scenario.snapshot.cursor + 1);
  const nextCursor = scenario.snapshot.cursor + 1;

  scenario.store.journal({
    kind: 'session',
    workspaceId: scenario.snapshot.workspaceId,
    sessionId: incoming.sessionId,
    cursor: nextCursor,
    projection: incoming
  });

  const current = scenario.store.getSnapshot().snapshot;
  expect(current?.cursor).toBe(nextCursor);
  expectMetadataCarry(
    current?.sessions.find((session) => session.sessionId === incoming.sessionId),
    incoming,
    scenario.session
  );
});

it.each(['metadata', 'persisted'] as const)('retains lazy activity across a %s reconnect', (source) => {
  const scenario = createLazyScenario();
  const incoming: Session = {...metadataRefresh(scenario.session, scenario.session.lastEventId + 5), source};
  const reconnect: Snapshot = {
    ...scenario.snapshot,
    cursor: scenario.snapshot.cursor + 20,
    sessions: [incoming, ...scenario.snapshot.sessions.slice(1)]
  };

  scenario.store.replace(reconnect);

  const current = scenario.store.getSnapshot().snapshot;
  expect(current?.cursor).toBe(reconnect.cursor);
  expectMetadataCarry(
    current?.sessions.find((session) => session.sessionId === incoming.sessionId),
    incoming,
    scenario.session
  );
});

it('accepts a restored failed activity snapshot into a fresh browser store', () => {
  const base = createBoardSnapshot();
  const template = firstSession(base);
  const failedSession: Session = {
    ...template,
    sessionId: 'restored-failure',
    state: 'idle',
    source: 'persisted',
    freshness: 'synced',
    latestTurn: {userTurnId: 'restored-turn', state: 'failed', error: 'restored failure'},
    activeTurns: [],
    lastActivityEventId: 18
  };
  const wireSnapshot = {
    ...base,
    sessions: [failedSession, ...base.sessions.slice(1)]
  };
  const restored = Schema.decodeUnknownSync(SnapshotSchema)(wireSnapshot);
  const store = createBoardStore(() => {});

  store.replace(restored);

  const storedSession = store
    .getSnapshot()
    .snapshot?.sessions.find((session) => session.sessionId === failedSession.sessionId);
  expect(Schema.decodeUnknownSync(SessionSchema)(storedSession)).toMatchObject({
    latestTurn: {state: 'failed', error: 'restored failure'},
    lastActivityEventId: 18
  });
});

it('does not carry an older failure past a higher execution watermark', () => {
  const scenario = createLazyScenario();
  const incoming: Session = {
    ...metadataRefresh(scenario.session, scenario.snapshot.cursor + 1),
    source: 'persisted',
    lastActivityEventId: (scenario.session.lastActivityEventId ?? 0) + 1
  };
  const reconnect: Snapshot = {
    ...scenario.snapshot,
    cursor: scenario.snapshot.cursor + 20,
    sessions: [incoming, ...scenario.snapshot.sessions.slice(1)]
  };

  scenario.store.replace(reconnect);

  const current = scenario.store.getSnapshot().snapshot;
  const session = current?.sessions.find((item) => item.sessionId === incoming.sessionId);
  expect(current?.cursor).toBe(reconnect.cursor);
  expect(session).toMatchObject({
    state: 'unknown',
    source: 'persisted',
    latestTurn: null,
    lastActivityEventId: incoming.lastActivityEventId
  });
  expect(session?.activitySource).toBeUndefined();
});

it.each([
  {caseName: 'an illustrative demo projection', overrides: {source: 'demo', freshness: 'illustrative'} as const},
  {caseName: 'a removed session', overrides: {removed: true} as const}
])('does not restore real activity onto $caseName', ({overrides}) => {
  const scenario = createLazyScenario();
  const incoming: Session = {
    ...metadataRefresh(scenario.session, scenario.snapshot.cursor + 1),
    ...overrides
  };

  scenario.store.journal({
    kind: 'session',
    workspaceId: scenario.snapshot.workspaceId,
    sessionId: incoming.sessionId,
    cursor: scenario.snapshot.cursor + 1,
    projection: incoming
  });

  const session = scenario.store.getSnapshot().snapshot?.sessions.find((item) => item.sessionId === incoming.sessionId);
  expect(session).toMatchObject({state: 'unknown', ...overrides, latestTurn: null});
  expect(session?.activitySource).toBeUndefined();
});

it('lets a newer durable execution projection replace lazy activity', () => {
  const scenario = createLazyScenario();
  const {activitySource: _lazySource, ...durableBase} = scenario.session;
  const durable: Session = {
    ...durableBase,
    state: 'waiting',
    source: 'persisted',
    freshness: 'synced',
    latestTurn: {userTurnId: 'durable-turn', state: 'waiting'},
    activeTurns: [{userTurnId: 'durable-active', state: 'waiting'}],
    lastObservedAt: 5678,
    lastEventId: scenario.snapshot.cursor + 1
  };
  const nextCursor = scenario.snapshot.cursor + 1;

  scenario.store.journal({
    kind: 'session',
    workspaceId: scenario.snapshot.workspaceId,
    sessionId: durable.sessionId,
    cursor: nextCursor,
    projection: durable
  });

  const current = scenario.store.getSnapshot().snapshot;
  const session = current?.sessions.find((item) => item.sessionId === durable.sessionId);
  expect(current?.cursor).toBe(nextCursor);
  expect(session).toMatchObject(durable);
  expect(session?.activitySource).toBeUndefined();
});

it('does not carry local activity into a replacement workspace', () => {
  const scenario = createLazyScenario();
  const {activitySource, ...metadataSession} = scenario.session;
  expect(activitySource).toBe('lazy');
  const replacementSession = metadataRefresh(metadataSession, 5);
  const replacement: Snapshot = {
    ...scenario.snapshot,
    workspaceId: 'another-workspace',
    cursor: 5,
    sessions: [replacementSession]
  };

  scenario.store.replace(replacement);

  const current = scenario.store.getSnapshot().snapshot;
  expect(current).toBe(replacement);
  expect(current?.cursor).toBe(5);
  expect(current?.sessions[0]?.state).toBe('unknown');
  expect(current?.sessions[0]?.source).toBe('metadata');
  expect(current?.sessions[0]?.activitySource).toBeUndefined();
});

it('drops retained awaiting-background activity after its last source disappears', () => {
  const base = createBoardSnapshot();
  const metadata: Session = {
    ...firstSession(base),
    state: 'unknown',
    source: 'metadata',
    freshness: 'unavailable',
    hasBackgroundTask: true,
    backgroundTaskSources: ['schedule'],
    lastEventId: 40
  };
  const store = createBoardStore(() => {});
  store.replace({...base, sessions: [metadata]});
  store.activity(base.workspaceId, {
    ...metadata,
    state: 'awaiting_background',
    source: 'persisted',
    freshness: 'synced'
  });
  store.journal({
    kind: 'session',
    workspaceId: base.workspaceId,
    sessionId: metadata.sessionId,
    cursor: base.cursor + 1,
    projection: {
      ...metadata,
      state: 'unknown',
      hasBackgroundTask: false,
      backgroundTaskSources: [],
      lastEventId: base.cursor + 1
    }
  });
  const retained = store.getSnapshot().snapshot?.sessions[0];
  expect(retained?.hasBackgroundTask).toBe(false);
  expect(retained?.state).toBe('idle');
  if (retained) expect(sessionActivityOf(retained)).toBe('idle');

  store.journal({
    kind: 'session',
    workspaceId: base.workspaceId,
    sessionId: metadata.sessionId,
    cursor: base.cursor + 2,
    projection: {
      ...metadata,
      state: 'unknown',
      hasBackgroundTask: true,
      backgroundTaskSources: ['schedule'],
      lastEventId: base.cursor + 2
    }
  });
  const resumed = store.getSnapshot().snapshot?.sessions[0];
  expect(resumed?.state).toBe('awaiting_background');
  if (resumed) expect(sessionActivityOf(resumed)).toBe('awaiting_background');
});
