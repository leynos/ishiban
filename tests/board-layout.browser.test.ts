/** @file Exercise computed board geometry and real SSE pulses in Chromium. */
import {afterAll, beforeAll, beforeEach, describe, expect, it} from 'bun:test';
import {createDemoSnapshot} from '../src/demo';
import {firstSession} from './board-fixtures';
import {
  BankRectsSchema,
  CLICK_RIGHT_EDGE_MARK_PROBE,
  DOCKED_GEOMETRY_PROBE,
  FailedReviewCueSchema,
  GeometrySchema,
  LIVE_CONNECTED_PREDICATE,
  MODE_VIEW_EXPRESSION,
  ModeViewSchema,
  MarkStylesSchema,
  PulseBoundsSchema,
  REPOSITORY_LINK_GEOMETRY_PROBE,
  RepositoryLinkGeometrySchema,
  REVEAL_SCROLL_PROBE,
  REVEAL_SETTLED_PREDICATE,
  RevealScrollSchema,
  SCROLL_PANE_PROBE,
  ScrollPaneSchema,
  STICKY_MARK_PROBE,
  StickyMarkSchema
} from './board-layout-probes';
import {verifyMarkVisualCues} from './board-layout-visual-cues';
import {createBrowserSession, openBrowserAtBoardViewport} from './browser-session';
import {boardFixtureResponse, publishBoardObservation} from './fixture-boundaries';
import {isBrowserEnabled} from './native-browser-environment';

const browserSession = createBrowserSession(`ishiban-layout-${process.pid}`);
const {browser, browserJson} = browserSession;
const snapshot = createDemoSnapshot();
const liveSnapshot = {
  ...snapshot,
  workspaceId: 'live-source-fixture',
  collector: {...snapshot.collector, state: 'following' as const},
  sessions: [
    {
      ...firstSession(snapshot),
      title: 'Live source task',
      source: 'metadata' as const,
      freshness: 'synced' as const,
      state: 'idle' as const
    }
  ]
};
let servedSnapshot = snapshot;
const sinks = new Set<ReadableStreamDefaultController<Uint8Array>>();
let server: ReturnType<typeof Bun.serve> | undefined;

/** Serve built assets and synthetic API boundaries; for example, GET /api/v1/snapshot. */
function fixtureResponse(request: Request): Response {
  return boardFixtureResponse(new URL(request.url).pathname, () => servedSnapshot, sinks);
}

/** Observe one task revision only; for example, watchPulse(snapshot.cursor + 1). */
async function watchPulse(cursor: number): Promise<void> {
  const selector = JSON.stringify(
    `[data-session-id="${firstSession(snapshot).sessionId}"] [data-session-update-pulse="${cursor}"]`
  );
  await browser(
    'eval',
    `(()=>{
    window.layoutObserver?.disconnect();window.layoutPulse=null;
    window.layoutObserver=new MutationObserver(()=>{
      const pulse=document.querySelector(${selector});if(!pulse)return;
      const task=pulse.parentElement,p=pulse.getBoundingClientRect(),b=task.getBoundingClientRect();
      const style=getComputedStyle(pulse),owner=getComputedStyle(task);
      window.layoutPulse={cursor:${cursor},pulseWidth:p.width,pulseHeight:p.height,
        taskWidth:b.width,taskHeight:b.height,parentPosition:owner.position,parentOverflow:owner.overflow,
        display:style.display,animation:style.animationName};
    });
    window.layoutObserver.observe(document.querySelector('.board-scroll'),{subtree:true,childList:true});
    return true;
  })()`
  );
}

/** Measure rendered board geometry; for example, await assertDockedGeometry(). */
async function assertDockedGeometry(): Promise<void> {
  const geometry = await browserJson(DOCKED_GEOMETRY_PROBE, GeometrySchema);
  expect(Math.abs(geometry.inspectorHeight - geometry.mainHeight)).toBeLessThan(1);
  expect(Math.abs(geometry.inspectorLeft - geometry.mainRight)).toBeLessThan(1);
  expect(Math.abs(geometry.paddingRight - geometry.rootFontSize * 0.6)).toBeLessThan(0.1);
}

/** Measure the table pane; for example, await measureScrollPane(). */
async function measureScrollPane() {
  return browserJson(SCROLL_PANE_PROBE, ScrollPaneSchema);
}

/** Wait for a browser SSE teardown or restart without guessing its timing. */
async function waitForSinkCount(expected: number): Promise<void> {
  const deadline = Date.now() + 2000;
  while (Date.now() < deadline) {
    if (sinks.size === expected) return;
    await Bun.sleep(20);
  }
  throw new Error(`Expected ${expected} owned SSE streams; found ${sinks.size}.`);
}

/** Return to an inert demo view after the live/demo switch case. */
async function restoreModeFixture(): Promise<void> {
  servedSnapshot = snapshot;
  await browser(
    'eval',
    `(()=>{const demo=[...document.querySelectorAll('.data-mode button')]
        .find((button)=>button.textContent?.includes('Demo data'));
      if(demo?.getAttribute('aria-pressed')==='false')demo.click();})()`
  );
  await waitForSinkCount(0);
}

/** Wait for React to commit each demo switch before checking stream teardown. */
async function switchToDemo(): Promise<void> {
  await browser('find', 'role', 'button', 'click', '--name', 'Demo data · 120 repositories', '--exact');
  await browser('wait', '--fn', 'document.body.innerText.includes("Demo data — no live connections")');
  await waitForSinkCount(0);
}

/** Exercise the real app's source switch through visible browser controls. */
async function verifyLiveDemoLiveSwitch(): Promise<void> {
  servedSnapshot = liveSnapshot;
  try {
    await browser('reload');
    await browser('wait', '--fn', LIVE_CONNECTED_PREDICATE);
    await waitForSinkCount(1);
    const live = await browserJson(MODE_VIEW_EXPRESSION, ModeViewSchema);
    expect(live.workspace).toContain('live-source-fixture');
    expect(live.connection).toContain('Connected');
    expect(live.mark).toContain('Live source task');

    await switchToDemo();
    const demo = await browserJson(MODE_VIEW_EXPRESSION, ModeViewSchema);
    expect(demo.workspace).toContain('leynos');
    expect(demo.connection).toContain('Demo data — no live connections');
    expect(demo.mark).toContain('Synthetic');
    expect(demo.mark).not.toContain('Live source task');

    await browser('find', 'role', 'button', 'click', '--name', 'Live · leynos', '--exact');
    await browser('wait', '--fn', LIVE_CONNECTED_PREDICATE);
    await waitForSinkCount(1);
    const resumed = await browserJson(MODE_VIEW_EXPRESSION, ModeViewSchema);
    expect(resumed.connection).toContain('Connected');
    expect(resumed.mark).toContain('Live source task');
    await switchToDemo();
  } finally {
    await restoreModeFixture();
  }
}

/** Start the owned loopback fixture and its uniquely named Chromium session. */
async function startBrowserFixture(): Promise<void> {
  server = Bun.serve({hostname: '127.0.0.1', port: 0, fetch: fixtureResponse});
  await openBrowserAtBoardViewport(browser, String(server.url));
}

/** Verify compact density hides the evidence glyph while retaining activity and accessible label. */
async function verifyCompactEvidence(): Promise<void> {
  await browser('select', 'select[aria-label="Mark density"]', 'compact');
  const styles = await browserJson(
    `(()=>{
    const mark=document.querySelector('button.session-mark');
    return {evidence:getComputedStyle(mark.querySelector('small')).display,
      activity:getComputedStyle(mark.querySelector('span')).display,
      label:mark.getAttribute('aria-label')};
  })()`,
    MarkStylesSchema
  );
  expect(styles.evidence).toBe('none');
  expect(styles.activity).not.toBe('none');
  expect(styles.label).toContain('Synthetic demo record');
}

/** Keep the reviewed rabbit visible beside a failed last-turn cue at Compact. */
async function verifyReviewedFailureCue(): Promise<void> {
  const reviewed = snapshot.sessions.find((session) => session.hasCodeRabbitReview === true);
  if (!reviewed) throw new Error('Expected a reviewed demo session');
  servedSnapshot = {
    ...snapshot,
    sessions: snapshot.sessions.map((session) =>
      session.sessionId === reviewed.sessionId
        ? {...session, latestTurn: {userTurnId: 'failed-reviewed-turn', state: 'failed' as const}}
        : session
    )
  };
  try {
    await browser('reload');
    await browser(
      'wait',
      '--fn',
      'document.querySelector("button.session-mark[data-coderabbit-review=true][data-last-turn-failed=true]") !== null'
    );
    await browser('select', 'select[aria-label="Mark density"]', 'compact');
    const cue = await browserJson(
      `(()=>{
        const mark=document.querySelector('button.session-mark[data-coderabbit-review="true"][data-last-turn-failed="true"]');
        const rabbit=mark.querySelector('.session-mark__rabbit');
        const failure=mark.querySelector('.session-mark__condition');
        return {rabbitDisplay:getComputedStyle(rabbit).display,
          failureDisplay:getComputedStyle(failure).display,failureText:failure.textContent};
      })()`,
      FailedReviewCueSchema
    );
    expect(cue.rabbitDisplay).toBe('block');
    expect(cue.failureDisplay).not.toBe('none');
    expect(cue.failureText).toBe('!');
  } finally {
    servedSnapshot = snapshot;
  }
}

/** Verify opening the inspector scrolls right to reveal a previously right-edge selected mark. */
async function verifyInspectorRevealsObscuredMark(): Promise<void> {
  await browser('select', 'select[aria-label="Mark density"]', 'comfortable');
  const beforeLeft = Number(await browser('eval', CLICK_RIGHT_EDGE_MARK_PROBE));
  await browser('wait', '--fn', `(document.querySelector(".board-scroll")?.scrollLeft ?? 0) > ${beforeLeft}`);
  await browser('wait', '--fn', REVEAL_SETTLED_PREDICATE);
  const result = await browserJson(REVEAL_SCROLL_PROBE, RevealScrollSchema);
  expect(result.scrollLeft).toBeGreaterThan(beforeLeft);
  expect(result.markLeft).toBeGreaterThanOrEqual(result.stickyRight - 1);
  expect(result.markRight).toBeLessThanOrEqual(result.clientRight + 1);
  expect(result.markRight <= result.clientRight - 31 || result.maxScrollLeft - result.scrollLeft < 1).toBe(true);
}

/** Verify horizontal table-pane scrolling remains available with and without a docked inspector. */
async function verifyHorizontalScrollWithInspector(): Promise<void> {
  const closed = await measureScrollPane();
  expect(closed.page).toBe(closed.viewport);
  expect(closed.content).toBeGreaterThan(closed.width);
  expect(closed.left).toBeGreaterThan(0);
  await browser('eval', "document.querySelector('button.session-mark').click()");
  const docked = await measureScrollPane();
  expect(docked.page).toBe(docked.viewport);
  expect(docked.width).toBeLessThan(closed.width);
  expect(docked.left).toBeGreaterThan(0);
  expect(docked.bottom).toBeLessThanOrEqual(docked.viewportHeight);
  expect(docked.pageHeight).toBe(docked.viewportHeight);
  expect(docked.verticalOverflow).toBeGreaterThan(0);
  await assertDockedGeometry();
}

/** Confirm two and three Comfortable panorama banks occupy neighbouring desktop tracks. */
async function verifyComfortableBankTracks(): Promise<void> {
  try {
    for (const repositoryCount of [40, 80]) {
      const expectedBanks = repositoryCount === 40 ? 2 : 3;
      const sessions = snapshot.sessions.filter(
        (session) => Number(session.repoFullName?.slice(-3)) <= repositoryCount
      );
      servedSnapshot = {...liveSnapshot, sessions};
      await browser('reload');
      await browser('wait', '--fn', 'document.querySelectorAll(".session-mark").length > 10');
      await browser('select', 'select[aria-label="Mark density"]', 'comfortable');
      await browser('wait', '--fn', `document.querySelector('.board-banks')?.dataset.bankCount === '${expectedBanks}'`);
      const banks = await browserJson(
        `[...document.querySelectorAll('.board-bank')].map((bank) => {
          const {left, right, top} = bank.getBoundingClientRect(); return {left, right, top};
        })`,
        BankRectsSchema
      );
      for (let index = 1; index < banks.length; index += 1) {
        expect(Math.abs(banks[index]!.top - banks[0]!.top)).toBeLessThan(1);
        expect(banks[index]!.left).toBeGreaterThanOrEqual(banks[index - 1]!.right);
      }
    }
  } finally {
    servedSnapshot = snapshot;
  }
}

/** Measure live linked repository rows against an unlinked single-line control. */
async function readRepositoryLinkGeometry() {
  return browserJson(REPOSITORY_LINK_GEOMETRY_PROBE, RepositoryLinkGeometrySchema);
}

/** Keep a long live linked name in a 12rem sticky, single-line Overview row. */
async function verifyLongLinkedRepositoryRows(): Promise<void> {
  const longName = `leynos/${'a'.repeat(92)}`;
  const first = firstSession(snapshot);
  const second = snapshot.sessions[1];
  if (!second) throw new Error('Expected a second fixture session');
  servedSnapshot = {
    ...liveSnapshot,
    sessions: [
      {...first, source: 'metadata', repoFullName: longName},
      {...second, source: 'metadata', repoFullName: 'unavailable'}
    ]
  };
  try {
    await browser('reload');
    await browser('wait', '--fn', 'document.querySelectorAll("[data-repository-row]").length === 2');
    for (const density of ['overview', 'compact'] as const) {
      await browser('select', 'select[aria-label="Mark density"]', density);
      const {rootFont, rows} = await readRepositoryLinkGeometry();
      const linked = rows.find((row) => row.name === longName);
      const unlinked = rows.find((row) => row.name === 'unavailable');
      if (!linked || !unlinked) throw new Error('Expected both live repository rows');
      expect(linked.links).toBe(2);
      expect(Math.abs(linked.width - 12 * rootFont)).toBeLessThan(1);
      expect(linked.height).toBeLessThanOrEqual(unlinked.height + 1);
    }
  } finally {
    servedSnapshot = snapshot;
  }
}

/** Wait for the committed cursor so a missed frame cannot pass as a quiet update. */
async function verifyQuietEnrichment(): Promise<void> {
  await browser('find', 'role', 'button', 'click', '--name', 'List', '--exact');
  await waitForSinkCount(1);
  const cursor = snapshot.cursor + 1;
  await watchPulse(cursor);
  publishBoardObservation(snapshot, sinks, cursor, 'quiet');
  await browser('wait', '--fn', `document.querySelector('.data-mode')?.dataset.cursor === '${cursor}'`);
  expect(await browser('eval', 'window.layoutPulse === null')).toBe('true');
}

describe.skipIf(!isBrowserEnabled)('real board layout', () => {
  beforeAll(startBrowserFixture, 75_000);

  beforeEach(async () => {
    await browser('reload');
    await browser('wait', '--fn', 'document.querySelectorAll(".session-mark").length > 10');
  }, 50_000);

  afterAll(async () => {
    try {
      await browser('close');
    } finally {
      await server?.stop(true);
      sinks.clear();
    }
  }, 35_000);

  it('hides compact evidence without hiding the activity glyph or accessible evidence', verifyCompactEvidence, 240_000);

  it(
    'renders compact+ PR target cut-outs and striped idle automation beside solid running tiles',
    () => verifyMarkVisualCues(browserSession),
    240_000
  );

  it('keeps the reviewed rabbit visible with a failed last-turn cue', verifyReviewedFailureCue, 240_000);

  it(
    'scrolls the table pane horizontally with and without a docked inspector',
    verifyHorizontalScrollWithInspector,
    240_000
  );

  it('places two and three Comfortable panorama banks side by side on desktop', verifyComfortableBankTracks, 240_000);

  it(
    'keeps long live repository links within single-line Overview and Compact rows',
    verifyLongLinkedRepositoryRows,
    240_000
  );

  it('hides a selected planning mark beneath the sticky repository column', async () => {
    await browser('eval', "document.querySelector('button.session-mark').click()");
    const state = await browserJson(STICKY_MARK_PROBE, StickyMarkSchema);
    expect(state.covered).toBe(true);
    expect(Math.abs(state.headingShift)).toBeLessThan(0.5);
    expect(state.padding).toBe('0px');
  }, 240_000);

  it('advances the live cursor without pulsing quiet collector enrichment', verifyQuietEnrichment, 240_000);

  it('bounds a live list pulse to its task button', async () => {
    await browser('find', 'role', 'button', 'click', '--name', 'List', '--exact');
    await watchPulse(snapshot.cursor + 1);
    expect(sinks.size).toBeGreaterThan(0);
    publishBoardObservation(snapshot, sinks, snapshot.cursor + 1);
    await browser('wait', '--fn', `window.layoutPulse?.cursor === ${snapshot.cursor + 1}`);
    const bounds = await browserJson('window.layoutPulse', PulseBoundsSchema);
    expect(bounds.cursor).toBe(snapshot.cursor + 1);
    expect(bounds.parentPosition).toBe('relative');
    expect(bounds.parentOverflow).toBe('clip');
    expect(bounds.pulseWidth).toBeLessThanOrEqual(bounds.taskWidth * 1.5 + 8);
    expect(bounds.pulseHeight).toBeLessThanOrEqual(bounds.taskHeight * 1.5 + 8);
    await browser('set', 'media', 'light', 'reduced-motion');
    await browser('wait', '--fn', 'matchMedia("(prefers-reduced-motion: reduce)").matches');
    await watchPulse(snapshot.cursor + 2);
    publishBoardObservation(snapshot, sinks, snapshot.cursor + 2);
    await browser('wait', '--fn', `window.layoutPulse?.cursor === ${snapshot.cursor + 2}`);
    const reduced = await browserJson('window.layoutPulse', PulseBoundsSchema);
    expect(reduced.cursor).toBe(snapshot.cursor + 2);
    expect(reduced.animation).toBe('none');
    expect(reduced.display).toBe('none');
  }, 240_000);

  it('reveals a selected task obscured by the docked inspector', verifyInspectorRevealsObscuredMark, 240_000);

  it('closes live observation in demo mode and resumes it on return', verifyLiveDemoLiveSwitch, 240_000);
});
