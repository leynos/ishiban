/** @file Exercise public stream callbacks for source evidence and invalid replay. */
import {expect, it, spyOn} from 'bun:test';
import {Effect, Fiber} from 'effect';
import {TestClock} from 'effect/testing';
import {liveConnection} from '../src/client';
import {createBoardStore, type BoardStore} from '../src/board-feed';
import type {Snapshot} from '../src/contracts';
import {createBoardSnapshot, firstSession} from './board-fixtures';
import {checkMatchingAnnotations, checkReconnectBaseline} from './client-annotation-event-checks';
import {ControlledEventSource, installControlledEventSource} from './controlled-event-source';

interface StreamScenario {
  readonly store: BoardStore;
  readonly initial: Snapshot;
  readonly refreshed: Snapshot;
  readonly source: ControlledEventSource;
  readonly fetchCount: () => number;
}

/** Run the real live connection against controlled fetch and EventSource boundaries. */
async function withLiveStream(check: (scenario: StreamScenario) => Effect.Effect<void>): Promise<void> {
  const restoreEventSource = installControlledEventSource();
  const initial = createBoardSnapshot();
  const refreshed: Snapshot = {
    ...initial,
    cursor: initial.cursor + 10,
    collector: {...initial.collector, state: 'resynced', generation: 9}
  };
  let fetchCount = 0;
  const snapshotFetch = Object.assign(
    async () => {
      fetchCount += 1;
      return Response.json(fetchCount === 1 ? initial : refreshed);
    },
    {preconnect: () => null}
  );
  const fetchSpy = spyOn(globalThis, 'fetch').mockImplementation(snapshotFetch);
  try {
    const store = createBoardStore();
    const scenario = Effect.gen(function* () {
      const connection = yield* Effect.forkChild(liveConnection(store));
      yield* TestClock.adjust('0 seconds');
      const source = ControlledEventSource.instances[0];
      if (!source) throw new Error('A valid snapshot must open the first source stream.');
      try {
        yield* check({store, initial, refreshed, source, fetchCount: () => fetchCount});
      } finally {
        yield* Fiber.interrupt(connection);
      }
    });
    const withClock = scenario.pipe(Effect.provide(TestClock.layer()));
    await Effect.runPromise(withClock);
  } finally {
    fetchSpy.mockRestore();
    restoreEventSource();
  }
}

it('applies valid source health and observation frames at their exact cursors', async () => {
  await withLiveStream(({store, initial, source, fetchCount}) =>
    Effect.sync(() => {
      expect(source.url).toBe(`/api/v1/events?after=${initial.cursor}`);
      const sourceCursor = initial.cursor + 1;
      const collector = {...initial.collector, state: 'running', generation: 2};
      source.send(
        'source',
        {cursor: sourceCursor, workspaceId: initial.workspaceId, projection: collector},
        sourceCursor
      );
      expect(store.getSnapshot().snapshot?.collector).toEqual(collector);
      expect(store.getSnapshot().snapshot?.cursor).toBe(sourceCursor);

      const observationCursor = sourceCursor + 1;
      const original = firstSession(initial);
      const session = {...original, title: 'Observed change', lastEventId: observationCursor};
      source.send(
        'observation',
        {
          cursor: observationCursor,
          workspaceId: initial.workspaceId,
          sessionId: original.sessionId,
          projection: session
        },
        observationCursor
      );
      expect(store.getSnapshot().snapshot?.sessions[0]?.title).toBe('Observed change');
      expect(store.getSnapshot().snapshot?.cursor).toBe(observationCursor);
      expect(fetchCount()).toBe(1);
    })
  );
});

const invalidFrames = [
  {
    name: 'malformed source payload',
    reason: 'malformed',
    send: (source: ControlledEventSource, initial: Snapshot) =>
      source.send('source', {cursor: initial.cursor + 1, workspaceId: initial.workspaceId}, initial.cursor + 1)
  },
  {
    name: 'mismatched source SSE cursor',
    reason: 'cursor_mismatch',
    send: (source: ControlledEventSource, initial: Snapshot) =>
      source.send(
        'source',
        {cursor: initial.cursor + 1, workspaceId: initial.workspaceId, projection: initial.collector},
        initial.cursor + 2
      )
  },
  {
    name: 'foreign source workspace',
    reason: 'workspace_mismatch',
    send: (source: ControlledEventSource, initial: Snapshot) =>
      source.send(
        'source',
        {cursor: initial.cursor + 1, workspaceId: 'foreign', projection: initial.collector},
        initial.cursor + 1
      )
  },
  {
    name: 'mismatched observation session identity',
    reason: 'invalid_identity',
    send: (source: ControlledEventSource, initial: Snapshot) =>
      source.send(
        'observation',
        {
          cursor: initial.cursor + 1,
          workspaceId: initial.workspaceId,
          sessionId: 'foreign-session',
          projection: firstSession(initial)
        },
        initial.cursor + 1
      )
  },
  {
    name: 'observation with an obsolete session revision',
    reason: 'session_event_mismatch',
    send: (source: ControlledEventSource, initial: Snapshot) => {
      const session = firstSession(initial);
      const cursor = initial.cursor + 1;
      source.send(
        'observation',
        {cursor, workspaceId: initial.workspaceId, sessionId: session.sessionId, projection: session},
        cursor
      );
    }
  },
  {
    name: 'reset required',
    reason: 'reset_required',
    send: (source: ControlledEventSource) => source.dispatchEvent(new Event('reset_required'))
  }
] as const;

it.each(invalidFrames)('rejects $name and fetches a fresh snapshot', async ({send, reason}) => {
  const warn = spyOn(console, 'warn').mockImplementation(() => null);
  try {
    await withLiveStream(({store, initial, refreshed, source, fetchCount}) =>
      Effect.gen(function* () {
        send(source, initial);
        expect(store.getSnapshot().snapshot).toEqual(initial);
        yield* TestClock.adjust('1 second');
        expect(warn.mock.calls).toEqual([['board.replay', reason, {attempt: 1, count: 1}]]);
        expect(fetchCount()).toBe(2);
        expect(source.closeCount).toBe(1);
        expect(store.getSnapshot().snapshot).toEqual(refreshed);
        expect(ControlledEventSource.instances[1]?.url).toBe(`/api/v1/events?after=${refreshed.cursor}`);
      })
    );
  } finally {
    warn.mockRestore();
  }
});

it('accepts matching annotations but ignores foreign and stale stream revisions', async () => {
  await withLiveStream(checkMatchingAnnotations);
});

it('replaces annotation rows from a reconnect baseline and rejects older updates', async () => {
  await withLiveStream(checkReconnectBaseline);
});

it('counts each scheduled replay once per reason even when console reporting fails', async () => {
  const warn = spyOn(console, 'warn').mockImplementation(() => {
    throw new Error('Console unavailable');
  });
  try {
    await withLiveStream(({fetchCount}) =>
      Effect.gen(function* () {
        for (const [index, type] of ['reset_required', 'source', 'reset_required'].entries()) {
          const source = ControlledEventSource.instances[index];
          if (!source) throw new Error('Missing replacement stream');
          source.send(type, {cursor: 1, workspaceId: 'must not escape'}, 1);
          source.dispatchEvent(new Event('reset_required'));
          yield* TestClock.adjust('1 second');
        }
        expect(fetchCount()).toBe(4);
        expect(warn.mock.calls).toEqual([
          ['board.replay', 'reset_required', {attempt: 1, count: 1}],
          ['board.replay', 'malformed', {attempt: 2, count: 1}],
          ['board.replay', 'reset_required', {attempt: 3, count: 2}]
        ]);
      })
    );
  } finally {
    warn.mockRestore();
  }
});
