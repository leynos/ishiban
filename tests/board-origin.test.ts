/** @file Validate mixed board origins, receipt replay and safe external routes. */
import {expect, it} from 'bun:test';
import {Schema} from 'effect';
import {advanceJournal} from '../src/board-transitions';
import {SnapshotSchema, type Session} from '../src/contracts';
import {sourceFor} from '../src/source-health';
import {resolveSessionDestination} from '../src/ui/session-destination';
import {createBoardSnapshot, firstSession} from './board-fixtures';

const base = createBoardSnapshot();
const primary = {
  ...base.collector,
  providerInstance: 'lody-default',
  state: 'disconnected',
  connectivity: 'offline',
  generation: 5
} as const;
const peer = {
  ...base.collector,
  providerInstance: 'local',
  state: 'following',
  connectivity: 'online',
  generation: 2,
  sourceFreshness: 'unknown'
} as const;
const workspaceId = 'workspace';
const root: Session = {
  ...firstSession(base),
  source: 'persisted',
  providerInstance: 'local',
  sessionId: 'public-parent',
  supportedActions: ['open'],
  navigation: {kind: 'lody-web', workspace: 'team', externalId: 'parent/id'}
};
const child: Session = {
  ...root,
  sessionId: 'public-child',
  parentSessionId: 'public-parent',
  navigation: {kind: 'lody-web', workspace: 'team', externalId: 'child?#'}
};

it('rejects unknown actions even alongside supported actions in a snapshot', () => {
  const decode = Schema.decodeUnknownSync(SnapshotSchema);
  const snapshot = {...base, sessions: [root]};
  expect(decode(snapshot).sessions[0]?.supportedActions).toEqual(['open']);
  const invalid = {...root, supportedActions: ['open', 'unknown_action']};
  expect(() => decode({...snapshot, sessions: [invalid]})).toThrow();
});

it('checks the explicit primary role against the published collector identity', () => {
  const collector = {...primary, providerInstance: 'custom', sources: [peer]};
  const named = {...root, providerInstance: 'custom'};
  expect(sourceFor(collector, {...named, isPrimarySource: true})).toBe(collector);
  expect(sourceFor(collector, {...named, isPrimarySource: false})).toBeUndefined();
  expect(sourceFor(collector, {...root, isPrimarySource: true})).toBeUndefined();
  expect(sourceFor(collector, {...root, isPrimarySource: false})).toBe(peer);
});

it('replays a peer receipt without replacing primary health or workflow evidence', () => {
  const initial = Schema.decodeUnknownSync(SnapshotSchema)({
    ...base,
    workspaceId,
    collector: {...primary, aggregateState: 'degraded', sources: [peer]},
    sessions: [root, child]
  });
  const receivedAt = '2026-12-19T12:05:00Z';
  const cursor = initial.cursor + 1;
  const result = advanceJournal(initial, {
    kind: 'session',
    workspaceId,
    cursor,
    receivedAt,
    sessionId: child.sessionId,
    projection: {...child, lastEventId: cursor}
  });
  if (!result.ok) throw new Error('Valid peer replay should commit');
  const next = result.snapshot;
  expect(next.collector.lastReceivedAt).toBeNull();
  expect(next.collector.aggregateState).toBe('degraded');
  expect(sourceFor(next.collector, child)).toMatchObject({lastReceivedAt: receivedAt, sourceFreshness: 'current'});
  expect(sourceFor(next.collector, {...root, providerInstance: 'lody-default'})).toBe(next.collector);
  expect(next.sessions[0]?.stage).toBe(root.stage);
  expect(initial.collector.sources?.[0]?.lastReceivedAt).toBeNull();
});

it('routes the external root and displayed child without using the public IDs', () => {
  const target = resolveSessionDestination({session: root, activitySession: child, workspaceId});
  expect(target).toEqual({kind: 'link', href: 'https://lody.ai/team/sessions/parent%2Fid?tab=session%3Achild%3F%23'});
  const native: Session = {...root, navigation: {kind: 'lody-native', workspace: workspaceId, externalId: 'origin_id'}};
  expect(resolveSessionDestination({session: native, workspaceId})).toEqual({
    kind: 'link',
    href: 'lody://session/origin_id?workspace=workspace'
  });
});

it.each([undefined, ''])('rejects a published route without an owner %#', (providerInstance) => {
  const session = {...root, providerInstance};
  expect(resolveSessionDestination({session, workspaceId})).toEqual({kind: 'unavailable'});
});

const rejected: readonly Partial<Session>[] = [
  {navigation: null},
  {navigation: {kind: 'lody-web', workspace: 'team', externalId: '\uD800'}},
  {navigation: {kind: 'lody-native', workspace: 'team', externalId: 's1'}},
  {navigation: undefined},
  {supportedActions: []},
  {providerInstance: 'other'},
  {navigation: {kind: 'lody-web', workspace: 'javascript:alert(1)', externalId: 's1'}},
  {navigation: {kind: 'lody-native', workspace: 'other', externalId: 's1'}}
];

it.each(rejected)('rejects unsupported or mismatched family target %#', (change) => {
  expect(resolveSessionDestination({session: root, activitySession: {...child, ...change}, workspaceId})).toEqual({
    kind: 'unavailable'
  });
});

it('rejects unsafe schemes in the wire contract and malformed public selectors', () => {
  const invalid = {...root, navigation: {kind: 'javascript', workspace: 'w', externalId: 'x'}};
  expect(() => Schema.decodeUnknownSync(SnapshotSchema)({...base, sessions: [invalid]})).toThrow();
  const invalidSlug: Session = {...root, navigation: {kind: 'lody-web', workspace: 'evil.com', externalId: 'x'}};
  expect(resolveSessionDestination({session: invalidSlug, workspaceId})).toEqual({kind: 'unavailable'});
});

it.each(['origin/id', 'a%2Fb', '.', '..', 'a.b', 'é'])('refuses a malformed native tab %s', (externalId) => {
  const navigation = {kind: 'lody-native', workspace: workspaceId, externalId} as const;
  const session = {...root, navigation};
  expect(resolveSessionDestination({session, workspaceId})).toEqual({kind: 'unavailable'});
});

it.each(['.', '..'])('preserves %s as a web query tab only', (externalId) => {
  const dot = {...child, navigation: {kind: 'lody-web', workspace: 'team', externalId} as const};
  expect(resolveSessionDestination({session: root, activitySession: dot, workspaceId})).toEqual({
    kind: 'link',
    href: `https://lody.ai/team/sessions/parent%2Fid?tab=session%3A${externalId}`
  });
  expect(resolveSessionDestination({session: dot, workspaceId})).toEqual({kind: 'unavailable'});
});
