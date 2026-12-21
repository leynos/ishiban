/**
 * @file Keep loopback browser fixtures' SSE streams, assets and observations consistent.
 * emptyInspectorResponse supplies scoped empty responses for the agent and
 * pull-request inspector paths without contacting an external service.
 */
import type {Snapshot} from '../src/contracts';
import {firstSession} from './board-fixtures';

/**
 * Open one retained SSE response and enqueue its connected comment.
 * @param sinks Streams owned by the fixture, so teardown can close each one.
 * @param headers Additional response headers such as cache policy.
 * @returns A streaming event response ready for the browser.
 */
export function openEventStream(
  sinks: Set<ReadableStreamDefaultController<Uint8Array>>,
  headers: Readonly<Record<string, string>> = {}
): Response {
  let ownedSink: ReadableStreamDefaultController<Uint8Array> | undefined;
  const stream = new ReadableStream<Uint8Array>({
    start(sink) {
      ownedSink = sink;
      sinks.add(sink);
      sink.enqueue(new TextEncoder().encode(': connected\n\n'));
    },
    cancel() {
      if (ownedSink) sinks.delete(ownedSink);
    }
  });
  return new Response(stream, {headers: {...headers, 'content-type': 'text/event-stream'}});
}

const BUILT_ASSETS = new Map([
  ['/', 'index.html'],
  ['/app.js', 'app.js'],
  ['/styles.css', 'styles.css'],
  ['/favicon.ico', 'favicon.ico'],
  ['/favicon.png', 'favicon.png'],
  ['/coderabbit-rabbit.svg', 'coderabbit-rabbit.svg']
]);

/**
 * Serve one built browser asset, or 404 for any other path.
 * @param pathname Request path that may name a built asset.
 * @returns The asset file, or an empty 404 response.
 */
export function builtAssetResponse(pathname: string): Response {
  const asset = BUILT_ASSETS.get(pathname);
  return asset
    ? new Response(Bun.file(new URL(`../ishiban/web/${asset}`, import.meta.url)))
    : new Response(null, {status: 404});
}

/**
 * Serve the demo board's synthetic API boundaries and built assets.
 * @param pathname Request path from the fixture's route handler.
 * @param readSnapshot Current snapshot, which a live-switch test may replace.
 * @param sinks Stream controllers owned by this fixture.
 * @returns The matching API or asset response.
 * @example
 * const response = boardFixtureResponse('/api/v1/snapshot', () => snapshot, sinks);
 */
export function boardFixtureResponse(
  pathname: string,
  readSnapshot: () => Snapshot,
  sinks: Set<ReadableStreamDefaultController<Uint8Array>>
): Response {
  if (pathname === '/api/v1/snapshot') return Response.json(readSnapshot());
  if (pathname === '/api/v1/events') return openEventStream(sinks);
  return builtAssetResponse(pathname);
}

/**
 * Publish one synthetic observation to every retained stream.
 * @param snapshot Workspace and session the observation claims.
 * @param sinks Stream controllers owned by this fixture.
 * @param cursor Journal cursor the synthetic revision claims.
 * @param change Publish a visible title change or quiet collector enrichment.
 * @example
 * publishBoardObservation(snapshot, sinks, snapshot.cursor + 1);
 */
export function publishBoardObservation(
  snapshot: Snapshot,
  sinks: Set<ReadableStreamDefaultController<Uint8Array>>,
  cursor: number,
  change: 'title' | 'quiet' = 'title'
): void {
  const session = firstSession(snapshot);
  const update = change === 'quiet' ? {activitySource: 'collector'} : {title: `${session.title} update ${cursor}`};
  const data = JSON.stringify({
    cursor,
    workspaceId: snapshot.workspaceId,
    sessionId: session.sessionId,
    projection: {...session, ...update, lastEventId: cursor}
  });
  const message = new TextEncoder().encode(`id: ${cursor}\nevent: observation\ndata: ${data}\n\n`);
  for (const sink of sinks) sink.enqueue(message);
}

/**
 * Supply scoped empty inspector responses to annotation fixtures.
 * @param url Agent or PR URL carrying the selected projection.
 * @param method Distinguishes the title refresh from the cached read.
 * @returns An empty response, or undefined for a non-inspector path.
 */
export function emptyInspectorResponse(url: URL, method = 'GET'): Response | undefined {
  const agent = url.pathname === '/api/v1/session-agent';
  if (!agent && url.pathname !== '/api/v1/session-pull-requests') return undefined;
  const workspaceId = url.searchParams.get('workspaceId');
  const sessionId = url.searchParams.get('sessionId');
  const revision = url.searchParams.get('lastEventId');
  if (![workspaceId, sessionId, revision].every(Boolean)) return new Response(null, {status: 400});
  const scope = {workspaceId, sessionId, lastEventId: Number(revision)};
  if (agent) return Response.json({...scope, outcome: 'unavailable', agent: null});
  if (method === 'POST') return Response.json({...scope, refresh: {isPartial: false, failure: null, defaults: 'ok'}});
  return Response.json({...scope, titles: {}, stack: {}});
}
