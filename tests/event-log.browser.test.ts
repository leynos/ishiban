/** @file Exercise the event log's paging, filters and row window in Chromium. */
import {afterAll, beforeAll, describe, expect, it} from 'bun:test';
import {Schema as S} from 'effect';
import {createDemoSnapshot} from '../src/demo';
import {createBrowserSession, openBrowserAtBoardViewport} from './browser-session';
import {boardFixtureResponse, builtAssetResponse} from './fixture-boundaries';
import {isBrowserEnabled} from './native-browser-environment';

const {browser, browserJson} = createBrowserSession(`ishiban-event-log-${process.pid}`);
const snapshot = createDemoSnapshot();
const sinks = new Set<ReadableStreamDefaultController<Uint8Array>>();
const reads: string[] = [];
let server: ReturnType<typeof Bun.serve> | undefined;

/** One synthetic page of the log; the older page ends it. */
function logPage(before: string | null) {
  const top = before ? Number(before) - 1 : 200;
  const entries = Array.from({length: before ? 40 : 80}, (_, index) => ({
    id: top - index,
    sessionId: `session-${'long'.repeat(20)}-${top - index}`,
    recorded: '2026-12-19T12:00:00Z',
    kind: 'send',
    title: `Event ${top - index}`,
    detail: `Turn started · ${'unbroken'.repeat(30)}`,
    repository: 'organization/a-repository-with-a-long-name',
    config: 'agent-configuration-identifier'
  }));
  return {
    workspaceId: snapshot.workspaceId,
    indexedThrough: 200,
    isIndexing: false,
    next: before ? null : 121,
    entries,
    repositories: ['a/b'],
    configs: ['agent']
  };
}

/** Serve the application at /log with a synthetic log and an inert board. */
function fixtureResponse(request: Request): Response {
  const url = new URL(request.url);
  if (url.pathname === '/log') return builtAssetResponse('/');
  if (url.pathname !== '/api/v1/event-log') return boardFixtureResponse(url.pathname, () => snapshot, sinks);
  reads.push(url.search);
  return Response.json(logPage(url.searchParams.get('before')));
}

/** Wait until the status line reports this many loaded events. */
async function loaded(count: number): Promise<void> {
  await browser('wait', '--fn', `document.body.innerText.includes("${count} events loaded")`);
}

/** Measure horizontal page overflow in CSS pixels. */
function overflow(): Promise<number> {
  return browserJson('document.documentElement.scrollWidth - document.documentElement.clientWidth', S.Number);
}

/** Page back, filter and check the recorded requests. */
async function verifyPagingAndFilters(): Promise<void> {
  await loaded(80);
  await browser('find', 'role', 'button', 'click', '--name', 'Load older events', '--exact');
  await loaded(120);
  expect(reads).toContain('?before=121');
  await browser('fill', 'input[name="repository"]', 'a/b');
  await browser('fill', 'input[name="config"]', 'agent');
  await browser('fill', 'input[name="q"]', 'turn');
  await browser('find', 'role', 'button', 'click', '--name', 'Apply filters', '--exact');
  await loaded(80);
  expect(reads.at(-1)).toBe('?q=turn&repository=a%2Fb&config=agent');
}

/** Scroll the windowed list until its oldest loaded row is mounted and visible. */
async function verifyLastRow(): Promise<void> {
  await browser(
    'wait',
    '--fn',
    `(()=>{const list=document.querySelector('ol[aria-label="Session events"]');
      const pane=list.parentElement; pane.scrollTop=pane.scrollHeight;
      const row=list.querySelector('li[data-index="79"]');
      if (!row) return false;
      const [inner,outer]=[row,pane].map((box)=>box.getBoundingClientRect());
      return inner.top<outer.bottom && inner.bottom>outer.top;})()`
  );
  const mounted = await browserJson('document.querySelectorAll("li[data-index]").length', S.Number);
  expect(mounted).toBeLessThan(80);
}

/** Keep the page inside the narrow and desktop viewports. */
async function verifyNoOverflow(): Promise<void> {
  for (const width of ['360', '1280']) {
    await browser('set', 'viewport', width, '900');
    await browser('wait', '--fn', `innerWidth === ${width}`);
    expect(await overflow()).toBeLessThanOrEqual(0);
  }
}

describe.skipIf(!isBrowserEnabled)('event log in Chromium', () => {
  beforeAll(async () => {
    server = Bun.serve({hostname: '127.0.0.1', port: 0, fetch: fixtureResponse});
    await openBrowserAtBoardViewport(browser, `${server.url}log`);
  }, 75_000);

  afterAll(async () => {
    try {
      await browser('close');
    } finally {
      await server?.stop(true);
    }
  }, 35_000);

  it('pages back and applies the filters', verifyPagingAndFilters, 120_000);
  it('reaches the last windowed row', verifyLastRow, 120_000);
  it('does not overflow at 360 px or 1280 px', verifyNoOverflow, 120_000);
});
