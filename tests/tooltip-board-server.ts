/** @file Serve the demo board and its SSE stream to the tooltip Chromium suite. */
import type {Snapshot} from '../src/contracts';
import {boardFixtureResponse, publishBoardObservation} from './fixture-boundaries';

/** One owned loopback fixture serving the demo board and a live event stream. */
export interface TooltipBoardServer {
  readonly url: string;
  sinkCount(): number;
  publishObservation(cursor: number): void;
  stop(): void;
}

/**
 * Start the demo snapshot, built assets and one observation stream.
 * @param snapshot Snapshot the fixture serves for the whole suite.
 * @returns The server address, a revision publisher and a bounded stop control.
 * @example
 * const server = startTooltipBoardServer(createDemoSnapshot());
 * server.publishObservation(13);
 * server.stop();
 */
export function startTooltipBoardServer(snapshot: Snapshot): TooltipBoardServer {
  const sinks = new Set<ReadableStreamDefaultController<Uint8Array>>();
  const server = Bun.serve({
    hostname: '127.0.0.1',
    port: 0,
    idleTimeout: 30,
    fetch(request) {
      return boardFixtureResponse(new URL(request.url).pathname, () => snapshot, sinks);
    }
  });
  return {
    url: String(server.url),
    sinkCount: () => sinks.size,
    publishObservation(cursor) {
      publishBoardObservation(snapshot, sinks, cursor);
    },
    stop() {
      void server.stop(true);
      sinks.clear();
    }
  };
}
