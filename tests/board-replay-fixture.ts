/**
 * @file Scope the live browser feed to one captured Falcon baseline.
 * Pair src/board-feed with src/client and tests/controlled-event-source so
 * captured responses and the controlled EventSource stay inside one test.
 * Both tests/board-replay-convergence.test.ts and
 * tests/provider-coexistence.test.tsx use this fixture.
 */
import {expect, spyOn} from 'bun:test';
import {cleanup, waitFor} from '@testing-library/react';
import {createBoardStore, type BoardStore} from '../src/board-feed';
import {liveFeed} from '../src/client';
import type {Snapshot} from '../src/contracts';
import {ControlledEventSource, installControlledEventSource} from './controlled-event-source';

interface Replay {
  readonly source: ControlledEventSource;
  readonly store: BoardStore;
  readonly requests: readonly string[];
}

/**
 * Keep captured Falcon responses and the live connection inside one test.
 * @param initial Snapshot whose cursor must initialize the stream.
 * @param check Scenario that sends frames and checks the resulting board.
 * @param replies Additional captured reads keyed by the exact request URL.
 * @throws {Error} If the stream fails to open or the scenario rejects.
 * @example await withBoardReplay(snapshot, ({requests}) => { expect(requests).toHaveLength(1); });
 */
export async function withBoardReplay(
  initial: Snapshot,
  check: (replay: Replay) => void | Promise<void>,
  replies: ReadonlyMap<string, unknown> = new Map()
): Promise<void> {
  const requests: string[] = [];
  const fetchCapture = Object.assign(
    async (url: RequestInfo | URL) => {
      const path = url instanceof Request ? url.url : String(url);
      requests.push(path);
      if (path === '/api/v1/snapshot') return Response.json(initial);
      if (replies.has(path)) return Response.json(replies.get(path));
      return new Response(null, {status: 404});
    },
    {preconnect: () => null}
  );
  const store = createBoardStore();
  const restore = installControlledEventSource();
  const fetchSpy = spyOn(globalThis, 'fetch').mockImplementation(fetchCapture);
  let stop: (() => void) | undefined;
  try {
    stop = liveFeed(store);
    await waitFor(() => expect(ControlledEventSource.instances).toHaveLength(1));
    const source = ControlledEventSource.instances[0];
    if (!source) throw new Error('Expected the initial snapshot to open a stream.');
    expect(source.url).toBe(`/api/v1/events?after=${initial.cursor}`);
    await check({source, store, requests});
  } finally {
    try {
      cleanup();
    } finally {
      stop?.();
      fetchSpy.mockRestore();
      restore();
    }
  }
}
