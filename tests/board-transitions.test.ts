/** @file Exercise application replay in Bun without transport or DOM fixtures. */
import {expect, it} from 'bun:test';
import {Buffer} from 'node:buffer';
import fc from 'fast-check';
import {createBoardStore, type BoardStore} from '../src/board-feed';
import {advanceJournal, type JournalChange, retainActivity, withActivity} from '../src/board-transitions';
import {createDemoSnapshot} from '../src/demo';
import {memoryFeed} from '../src/memory-feed';
import {cuesForSnapshot, unexpiredCues} from '../src/session-cues';

const seed = createDemoSnapshot();
const first = seed.sessions[0];
if (!first) throw new Error('A session is required for replay');
const session = {...first, source: 'metadata', state: 'unknown', lastEventId: 1, lastActivityEventId: 1} as const;
const snapshot = {...seed, cursor: 1, collector: {...seed.collector, state: 'following'}, sessions: [session]};
const event = {
  kind: 'session',
  workspaceId: snapshot.workspaceId,
  cursor: 2,
  sessionId: session.sessionId,
  projection: {...session, lastEventId: 2}
} as const;

/** Require successful application in scenarios that need the accepted projection. */
function acceptedSnapshot(...args: Parameters<typeof advanceJournal>) {
  const result = advanceJournal(...args);
  if (!result.ok) throw new Error(result.reason);
  return result.snapshot;
}

const invalid: readonly [JournalChange, string][] = [
  [{...event, workspaceId: 'foreign'}, 'workspace_mismatch'],
  [{...event, sessionId: 'other'}, 'invalid_identity'],
  [{...event, cursor: 2.5}, 'invalid_cursor'],
  [{...event, cursor: -1}, 'invalid_cursor'],
  [{...event, projection: session}, 'session_event_mismatch']
];

it.each(invalid)('rejects invalid change %# without advancing before recovery', (change, reason) => {
  const store = createBoardStore();
  memoryFeed(snapshot, [change, event])(store);
  expect(store.getSnapshot()).toEqual({snapshot, connection: `Replay interrupted (${reason})`});
  memoryFeed(snapshot, [event])(store);
  const recovered = store.getSnapshot();
  expect(recovered.connection).toBe('Connected');
  expect(recovered.snapshot?.cursor).toBe(2);
  expect(recovered.snapshot).toBe(acceptedSnapshot(recovered.snapshot, event));
});

it('carries matching local activity through metadata only and rejects obsolete responses', () => {
  const resolved = {...session, source: 'persisted', state: 'waiting'} as const;
  expect(withActivity(snapshot, 'foreign', resolved)).toBeUndefined();
  expect(withActivity(snapshot, snapshot.workspaceId, {...resolved, sessionId: 'other'})).toBeUndefined();
  expect(withActivity(snapshot, snapshot.workspaceId, {...resolved, lastEventId: 0})).toBeUndefined();
  const owner = {...session, providerInstance: 'other', isPrimarySource: false};
  const scoped = withActivity({...snapshot, sessions: [owner]}, snapshot.workspaceId, {
    ...resolved,
    isPrimarySource: true
  });
  expect(scoped?.sessions[0]).toMatchObject({providerInstance: 'other', isPrimarySource: false});
  const current = withActivity(snapshot, snapshot.workspaceId, resolved);
  const retained = acceptedSnapshot(current, event);
  expect(retained.sessions[0]).toMatchObject({state: 'waiting', activitySource: 'lazy', lastEventId: 2});
  const newer = acceptedSnapshot(retained, {
    ...event,
    cursor: 3,
    projection: {...session, lastActivityEventId: 3, lastEventId: 3}
  });
  expect(newer.sessions[0]?.state).toBe('unknown');
});

it('cues when a branch is found behind an unchanged pull request', () => {
  const link = {url: 'https://github.com/leynos/ishiban/pull/3', title: 'Fix it', status: 'open'};
  const inferred = {...link, inferredFrom: 'leynos/ishiban:fix'};
  const before = {...snapshot, sessions: [{...session, pullRequests: [link]}]};
  const cues = (pullRequest: typeof link) => {
    const next = {...before, cursor: 2, sessions: [{...session, lastEventId: 2, pullRequests: [pullRequest]}]};
    return [...cuesForSnapshot(before, next, new Map(), 0).keys()];
  };
  expect(cues(link)).toEqual([]);
  expect(cues(inferred)).toHaveLength(1);
});

const linked = {
  supportedActions: ['activity', 'open'],
  navigation: {kind: 'lody-web', workspace: 'team', externalId: 'owner-id'}
} as const;
const unlinked = {supportedActions: [], navigation: null} as const;

it.each([
  {change: 'remove', current: linked, conflicting: unlinked},
  {change: 'grant', current: unlinked, conflicting: linked}
])('does not let lazy activity $change authoritative session capabilities', ({current, conflicting}) => {
  const owner = {...session, providerInstance: 'owner', isPrimarySource: false, ...current};
  const initial = {...snapshot, sessions: [owner]};
  const resolved = withActivity(initial, initial.workspaceId, {
    ...session,
    ...conflicting,
    providerInstance: 'foreign',
    isPrimarySource: true,
    source: 'persisted',
    state: 'running'
  });
  const enriched = resolved?.sessions[0];
  expect(enriched).toMatchObject({
    state: 'running',
    activitySource: 'lazy',
    providerInstance: 'owner',
    isPrimarySource: false
  });
  expect(enriched?.supportedActions).toEqual(current.supportedActions);
  expect(enriched?.navigation).toEqual(current.navigation);

  // Only a fresh board projection may change capabilities without a new execution.
  const projection = {...owner, ...conflicting, lastEventId: event.cursor};
  const replay = acceptedSnapshot(resolved, {...event, projection});
  const replacement = retainActivity(resolved, {...initial, sessions: [projection], cursor: event.cursor});
  for (const next of [replay, replacement]) {
    expect(next.sessions[0]).toMatchObject({state: 'running', activitySource: 'lazy', ...conflicting});
  }
});

it('advances quiet enrichment without a cue and expires a subsequent task change', () => {
  const quiet = acceptedSnapshot(snapshot, {
    ...event,
    projection: {...event.projection, activitySource: 'collector', state: 'running'}
  });
  expect(quiet.cursor).toBe(2);
  expect(cuesForSnapshot(snapshot, quiet, new Map(), 100).size).toBe(0);
  const next = acceptedSnapshot(quiet, {
    ...event,
    cursor: 3,
    projection: {...session, lastEventId: 3, title: 'Task change'}
  });
  const cues = cuesForSnapshot(quiet, next, new Map(), 200);
  expect(cues.get(session.sessionId)?.revision).toBe(3);
  expect(cuesForSnapshot(next, next, cues, 1100).size).toBe(0);
});

it('binds transfer notices to an unresolved revision and retains them only across metadata', () => {
  const store = createBoardStore();
  store.replace(snapshot);
  const notice = {
    workspaceId: snapshot.workspaceId,
    sessionId: session.sessionId,
    revision: 1,
    message: 'Transfer pending'
  };
  const initial = store.getSnapshot();
  for (const mismatch of [{workspaceId: 'foreign'}, {sessionId: 'missing'}, {revision: 0}]) {
    store.activityNotice({...notice, ...mismatch});
    expect(store.getSnapshot()).toBe(initial);
  }
  store.activityNotice(notice);
  expect(store.getSnapshot().snapshot?.sessions[0]?.activityNotice).toBe(notice.message);
  store.journal(event);
  expect(store.getSnapshot().snapshot?.sessions[0]?.activityNotice).toBe(notice.message);
  store.journal({...event, cursor: 3, projection: {...session, lastEventId: 3, lastActivityEventId: 3}});
  expect(store.getSnapshot().snapshot?.sessions[0]?.activityNotice).toBeUndefined();
});

const revision = fc.integer({min: 1, max: 1000});

it('rejects mismatched generated identities and revisions without publishing', () => {
  fc.assert(
    fc.property(fc.string(), fc.string(), revision, (workspaceId, sessionId, cursor) => {
      const store = createBoardStore();
      store.replace({...snapshot, workspaceId, cursor});
      const initial = store.getSnapshot();
      const projection = {...session, sessionId, lastEventId: cursor + 1};
      const change = {...event, cursor: cursor + 1, projection, sessionId, workspaceId};
      for (const invalidChange of [
        {...change, workspaceId: `${workspaceId}!`},
        {...change, sessionId: `${sessionId}!`},
        {...change, cursor: cursor + 2}
      ]) {
        expect(store.journal(invalidChange).ok).toBe(false);
        expect(store.getSnapshot()).toBe(initial);
      }
    })
  );
});

it('replays generated cursors monotonically and stops at the first rejection', () => {
  const valid = fc.array(revision, {minLength: 1, maxLength: 20});
  const bad = fc.oneof(
    revision.map((value) => -value),
    revision.map((value) => value + 0.5)
  );
  fc.assert(
    fc.property(valid, bad, (cursors, rejected) => {
      const store = createBoardStore((notify) => notify());
      const seen: number[] = [];
      store.subscribe(() => {
        const state = store.getSnapshot();
        if (state.snapshot && state.connection === 'Connected') seen.push(state.snapshot.cursor);
      });
      const changes = [...cursors, cursors[0] ?? 1, rejected, 2000].map((cursor) => ({
        ...event,
        cursor,
        projection: {...session, lastEventId: cursor}
      }));
      memoryFeed(snapshot, changes)(store);
      const expected = [snapshot.cursor];
      for (const cursor of cursors) {
        if (cursor > Math.max(...expected)) expected.push(cursor);
      }
      expect(seen).toEqual(expected);
      expect(store.getSnapshot().connection).toBe('Replay interrupted (invalid_cursor)');
    })
  );
});

it('carries generated lazy activity only across matching revisions and execution watermarks', () => {
  fc.assert(
    fc.property(revision, fc.boolean(), fc.boolean(), (basis, matches, advances) => {
      const original = {...session, lastEventId: basis, lastActivityEventId: basis};
      const base = {...snapshot, cursor: basis, sessions: [original]};
      const result = withActivity(base, base.workspaceId, {
        ...original,
        lastEventId: matches ? basis : basis - 1,
        state: 'waiting',
        source: 'persisted'
      });
      expect(Boolean(result)).toBe(matches);
      const update = {...original, lastEventId: basis + 1, lastActivityEventId: advances ? basis + 1 : basis};
      const refreshed = retainActivity(result, {...base, cursor: basis + 1, sessions: [update]});
      const shouldCarry = matches && !advances;
      expect(refreshed.sessions[0]?.state).toBe(shouldCarry ? 'waiting' : 'unknown');
    })
  );
});

/** Give each revision the same meaning over both transports, including repeated clears. */
function applyEdit(store: BoardStore, next: number, stream: boolean) {
  const annotation = next % 2 === 0 ? null : {status: null, note: String(next), updatedAt: '2026-12-01T00:00:00Z'};
  if (stream)
    store.streamAnnotation({workspaceId: snapshot.workspaceId, taskId: session.sessionId, annotation, revision: next});
  else store.annotation(snapshot.workspaceId, session.sessionId, annotation, next);
  return annotation?.note;
}

it('keeps the newest task response, stream event or clear across generated orderings', () => {
  const edit = fc.record({revision: fc.integer({min: 1, max: 12}), stream: fc.boolean()});
  fc.assert(
    fc.property(fc.array(edit, {minLength: 1}), (changes) => {
      const store = createBoardStore();
      store.replace(snapshot);
      let latest = 0;
      let note: string | undefined;
      for (const change of changes) {
        const applied = applyEdit(store, change.revision, change.stream);
        if (change.revision > latest) {
          latest = change.revision;
          note = applied;
        }
        expect(store.getSnapshot().snapshot?.taskAnnotations?.[session.sessionId]?.note).toBe(note);
      }
    })
  );
});

it('generates no collector pulse and expires changed task cues exactly at their deadline', () => {
  fc.assert(
    fc.property(revision, fc.string(), fc.integer({min: -1, max: 1}), (now, title, offset) => {
      const base = {...snapshot, sessions: [{...session, title}]};
      const enriched = {...session, title, lastEventId: 2, activitySource: 'collector', state: 'running'} as const;
      const quiet = {...base, cursor: 2, sessions: [enriched]};
      expect(cuesForSnapshot(base, quiet, new Map(), now).size).toBe(0);
      const next = {...quiet, cursor: 3, sessions: [{...enriched, title: `${title}!`, lastEventId: 3}]};
      const cues = cuesForSnapshot(quiet, next, new Map(), now);
      const cue = cues.get(session.sessionId);
      if (!cue) throw new Error('Expected a title change cue');
      expect(unexpiredCues(cues, cue.expiresAt + offset).has(session.sessionId)).toBe(offset < 0);
    })
  );
});

it('keeps discoveries and updates in the snapshot’s UTF-8 byte order', () => {
  const ids = fc.array(fc.constantFrom('a', 'A', 'a/b', 'z', '\uE000', '\u{10000}', 'é', 'e\u0301'));
  fc.assert(
    fc.property(ids, (arrivals) => {
      const store = createBoardStore();
      const frames = arrivals.map((sessionId, index) => ({
        ...event,
        sessionId,
        cursor: index + 2,
        projection: {...session, sessionId, lastEventId: index + 2}
      }));
      memoryFeed({...snapshot, sessions: []}, frames)(store);
      const expected = [...new Set(arrivals)].toSorted((left, right) =>
        Buffer.compare(Buffer.from(left), Buffer.from(right))
      );
      expect(store.getSnapshot().snapshot?.sessions.map((row) => row.sessionId)).toEqual(expected);
    })
  );
});
