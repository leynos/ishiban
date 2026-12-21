/** @file Verify scheduled transport recovery and cancellation with virtual time. */
import {expect, it, spyOn} from 'bun:test';
import {Effect, Fiber} from 'effect';
import {TestClock} from 'effect/testing';
import {liveConnection} from '../src/client';
import {createBoardStore, type BoardStore} from '../src/board-feed';
import {createDemoSnapshot} from '../src/demo';
import {ControlledEventSource, installControlledEventSource} from './controlled-event-source';

type RecoveryScenario = (store: BoardStore, connection: Fiber.Fiber<void, unknown>) => Effect.Effect<void>;

/** Own fetch and virtual time; for example, verifyRecovery(snapshotFetch, checkClosedStream). */
async function verifyRecovery(fetchResponse: typeof fetch, scenario: RecoveryScenario): Promise<void> {
  const fetchSpy = spyOn(globalThis, 'fetch').mockImplementation(fetchResponse);
  try {
    const store = createBoardStore();
    const recovery = Effect.gen(function* () {
      const connection = yield* Effect.forkChild(liveConnection(store));
      yield* scenario(store, connection);
    });
    const withClock = recovery.pipe(Effect.provide(TestClock.layer()));
    await Effect.runPromise(withClock);
  } finally {
    fetchSpy.mockRestore();
  }
}

it('retries beyond four failed snapshots and stops retrying when cancelled', async () => {
  let attempts = 0;
  // Bun's fetch boundary includes a preconnect method, even for HTTP failures.
  const unavailableFetch = Object.assign(
    async () => {
      attempts += 1;
      return new Response('Temporarily unavailable', {status: 503});
    },
    {
      preconnect: () => {
        // A failed HTTP fixture never opens a socket.
      }
    }
  );
  const scenario: RecoveryScenario = (store, connection) =>
    Effect.gen(function* () {
      yield* TestClock.adjust('5 seconds');
      expect(attempts).toBe(6);
      expect(store.getSnapshot().connection).toBe('Reconnecting');
      yield* Fiber.interrupt(connection);
      yield* TestClock.adjust('10 seconds');
      expect(attempts).toBe(6);
    });
  const warn = spyOn(console, 'warn').mockImplementation(() => null);
  try {
    await verifyRecovery(unavailableFetch, scenario);
    expect(warn.mock.calls).toEqual(
      Array.from({length: 6}, (_, index) => ['board.reconnect', 'snapshot_unavailable', {attempt: index + 1}])
    );
  } finally {
    warn.mockRestore();
  }
});

it('resnapshots a permanently closed stream while leaving browser reconnects alone', async () => {
  const restoreEventSource = installControlledEventSource();
  const warn = spyOn(console, 'warn').mockImplementation(() => null);
  let attempts = 0;
  const snapshotFetch = Object.assign(
    async () => {
      attempts += 1;
      return Response.json(createDemoSnapshot());
    },
    {preconnect: () => null}
  );
  try {
    const scenario: RecoveryScenario = (store, connection) =>
      Effect.gen(function* () {
        yield* TestClock.adjust('0 seconds');
        const source = ControlledEventSource.instances[0];
        if (!source) throw new Error('A successful snapshot must open its stream');
        source.readyState = source.CONNECTING;
        source.dispatchEvent(new Event('error'));
        yield* TestClock.adjust('1 second');
        expect(attempts).toBe(1);
        expect(source.closeCount).toBe(0);
        expect(store.getSnapshot().connection).toBe('Reconnecting');
        source.readyState = source.CLOSED;
        source.dispatchEvent(new Event('error'));
        yield* TestClock.adjust('1 second');
        expect(attempts).toBe(2);
        expect(source.closeCount).toBe(1);
        expect(ControlledEventSource.instances).toHaveLength(2);
        yield* Fiber.interrupt(connection);
        yield* TestClock.adjust('10 seconds');
        expect(attempts).toBe(2);
        const replacement = ControlledEventSource.instances[1];
        expect(replacement?.closeCount).toBe(1);
      });
    await verifyRecovery(snapshotFetch, scenario);
    expect(warn.mock.calls).toEqual([['board.reconnect', 'stream_closed', {attempt: 1}]]);
  } finally {
    warn.mockRestore();
    restoreEventSource();
  }
});

it('reports network and decoding failures without copying response bodies or exception text', async () => {
  const warn = spyOn(console, 'warn').mockImplementation(() => null);
  let first = true;
  const snapshot = Object.assign(
    async () => {
      if (first) {
        first = false;
        throw new Error('private host');
      }
      return new Response('private response');
    },
    {preconnect: () => null}
  );
  try {
    await verifyRecovery(snapshot, (_, connection) =>
      Effect.gen(function* () {
        yield* TestClock.adjust('1 second');
        yield* Fiber.interrupt(connection);
      })
    );
    expect(warn.mock.calls).toEqual([
      ['board.reconnect', 'snapshot_unavailable', {attempt: 1}],
      ['board.reconnect', 'snapshot_invalid', {attempt: 2}]
    ]);
  } finally {
    warn.mockRestore();
  }
});
