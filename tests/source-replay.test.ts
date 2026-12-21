/** @file Check owner isolation across interleaved discovery, observations and outages. */
import {expect, it} from 'bun:test';
import fc from 'fast-check';
import {advanceJournal, type JournalChange} from '../src/board-transitions';
import type {Snapshot} from '../src/contracts';
import {createBoardSnapshot, firstSession} from './board-fixtures';

const base = createBoardSnapshot();
const initial: Snapshot = {
  ...base,
  sessions: [],
  collector: {
    ...base.collector,
    sources: ['east', 'west'].map((providerInstance) => ({
      ...base.collector,
      providerInstance,
      connectivity: 'online',
      state: 'following'
    }))
  }
};

interface Step {
  readonly owner: string;
  readonly kind: 'online' | 'offline' | 'discovery' | 'observation';
}

const step = fc.record({
  owner: fc.constantFrom('east', 'west'),
  kind: fc.constantFrom(...(['online', 'offline', 'discovery', 'observation'] as const))
});

/** Build a full health frame or a session update in workspace cursor order. */
function frame(snapshot: Snapshot, {owner, kind}: Step): JournalChange {
  const cursor = snapshot.cursor + 1;
  const {workspaceId, collector} = snapshot;
  if (kind === 'online' || kind === 'offline') {
    const state = kind === 'online' ? 'following' : 'disconnected';
    const sources = collector.sources?.map((source) =>
      source.providerInstance === owner ? {...source, connectivity: kind, state} : source
    );
    return {kind: 'collector', cursor, workspaceId, projection: {...collector, sources}};
  }
  const sessionId = `${owner}-task`;
  return {
    kind: 'session',
    cursor,
    workspaceId,
    sessionId,
    receivedAt: new Date(cursor * 1000).toISOString(),
    projection: {
      ...firstSession(base),
      sessionId,
      providerInstance: owner,
      lastEventId: cursor,
      source: kind === 'discovery' ? 'metadata' : 'persisted'
    }
  };
}

/** Compare all evidence, including workflow stage, with the source's isolated replay. */
function evidence(snapshot: Snapshot, owner: string) {
  return {
    health: snapshot.collector.sources?.find((source) => source.providerInstance === owner),
    sessions: snapshot.sessions.filter((session) => session.providerInstance === owner)
  };
}

/** A generated valid event must apply without forcing a baseline refresh. */
function applyFrame(snapshot: Snapshot, change: JournalChange): Snapshot {
  const result = advanceJournal(snapshot, change);
  if (!result.ok) throw new Error(result.reason);
  return result.snapshot;
}

/** Only the observing provider should receive a fresh timestamp. */
function checkReceipt(snapshot: Snapshot, owner: string, change: JournalChange): void {
  if (change.kind !== 'session') return;
  const health = evidence(snapshot, owner).health;
  expect(health?.lastReceivedAt).toBe(change.receivedAt);
  expect(health?.sourceFreshness).toBe(health?.connectivity === 'online' ? 'current' : 'stale');
}

/** Delivered facts can be repeated in any order once the cursor has advanced. */
function checkDuplicates(snapshot: Snapshot, history: readonly JournalChange[]): void {
  for (const change of history.toReversed()) {
    expect(applyFrame(snapshot, change)).toBe(snapshot);
  }
}

it('keeps peer health and workflow evidence isolated across interleaved updates and duplicate replay', () => {
  fc.assert(
    fc.property(fc.array(step, {minLength: 1, maxLength: 32}), (steps) => {
      let snapshot = initial;
      const history: JournalChange[] = [];
      for (const action of steps) {
        const other = action.owner === 'east' ? 'west' : 'east';
        const before = structuredClone(evidence(snapshot, other));
        const change = frame(snapshot, action);
        snapshot = applyFrame(snapshot, change);
        expect(evidence(snapshot, other)).toEqual(before);
        checkReceipt(snapshot, action.owner, change);
        history.push(change);
      }
      checkDuplicates(snapshot, history);
    })
  );
});
