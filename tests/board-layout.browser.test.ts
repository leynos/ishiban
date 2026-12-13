/** @file Exercise computed board geometry and real SSE pulses in Chromium. */
import {afterAll, beforeAll, beforeEach, describe, expect, it} from 'bun:test';
import {Schema} from 'effect';
import {createDemoSnapshot} from '../src/demo';
import {firstSession} from './board-fixtures';
import {createBrowserSession} from './browser-session';
import {boardFixtureResponse, publishBoardObservation} from './fixture-boundaries';
import {isBrowserEnabled} from './native-browser-environment';

const {browser, browserJson} = createBrowserSession(`ishiban-layout-${process.pid}`);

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
const ModeViewSchema = Schema.Struct({
  workspace: Schema.String,
  connection: Schema.String,
  mark: Schema.String
});
const GeometrySchema = Schema.Struct({
  mainHeight: Schema.Number,
  inspectorHeight: Schema.Number,
  mainRight: Schema.Number,
  inspectorLeft: Schema.Number,
  paddingRight: Schema.Number,
  rootFontSize: Schema.Number
});
const ScrollPaneSchema = Schema.Struct({
  left: Schema.Number,
  width: Schema.Number,
  content: Schema.Number,
  page: Schema.Number,
  viewport: Schema.Number
});
const MarkStylesSchema = Schema.Struct({evidence: Schema.String, activity: Schema.String, label: Schema.String});
const CutoutStyleSchema = Schema.Struct({
  content: Schema.String,
  width: Schema.Number,
  height: Schema.Number,
  position: Schema.String,
  top: Schema.NullOr(Schema.Number),
  right: Schema.NullOr(Schema.Number),
  edgeRgb: Schema.String,
  backgroundImage: Schema.String
});

const StickyMarkSchema = Schema.Struct({covered: Schema.Boolean, headingShift: Schema.Number, padding: Schema.String});
const PulseBoundsSchema = Schema.Struct({
  cursor: Schema.Number,
  pulseWidth: Schema.Number,
  pulseHeight: Schema.Number,
  taskWidth: Schema.Number,
  taskHeight: Schema.Number,
  parentPosition: Schema.String,
  parentOverflow: Schema.String,
  display: Schema.String,
  animation: Schema.String
});

const MODE_VIEW_EXPRESSION = `(()=>({workspace:document.querySelector('.board-workspace')?.textContent??'',
  connection:document.querySelector('.source-health span')?.textContent??'',
  mark:document.querySelector('button.session-mark')?.getAttribute('aria-label')??''}))()`;

const LIVE_CONNECTED_PREDICATE = `(()=>
  document.querySelector('.board-workspace')?.textContent?.includes('live-source-fixture')&&
  document.querySelector('.source-health span')?.textContent?.includes('Connected'))()`;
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
  const geometry = await browserJson(
    `(()=>{
      const main=document.querySelector('.board-main').getBoundingClientRect();
      const inspector=document.querySelector('.session-inspector').getBoundingClientRect();
      const scroll=document.querySelector('.board-scroll');
      return {mainHeight:main.height,inspectorHeight:inspector.height,
        mainRight:main.right,inspectorLeft:inspector.left,
        paddingRight:Number.parseFloat(getComputedStyle(scroll).paddingRight),
        rootFontSize:Number.parseFloat(getComputedStyle(document.documentElement).fontSize)};
    })()`,
    GeometrySchema
  );
  expect(Math.abs(geometry.inspectorHeight - geometry.mainHeight)).toBeLessThan(1);
  expect(Math.abs(geometry.inspectorLeft - geometry.mainRight)).toBeLessThan(1);
  expect(Math.abs(geometry.paddingRight - geometry.rootFontSize * 0.6)).toBeLessThan(0.1);
}

/** Measure the table pane; for example, await measureScrollPane(). */
async function measureScrollPane() {
  return browserJson(
    `(()=>{const s=document.querySelector('.board-scroll');
        s.scrollLeft=s.scrollWidth;
        return {left:s.scrollLeft,width:s.clientWidth,content:s.scrollWidth,
          page:document.documentElement.scrollWidth,viewport:innerWidth};})()`,
    ScrollPaneSchema
  );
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

/** Count only observers that actually scan session marks. */
async function installObserverProbe(): Promise<void> {
  await browser(
    'eval',
    `(()=>{const original=window.IntersectionObserver;
      window.modeObserver={markObservers:new Set(),closedObservers:new Set(),original};
      window.IntersectionObserver=function(callback,options){
        const observer=new original(callback,options);
        const observe=observer.observe.bind(observer);
        const disconnect=observer.disconnect.bind(observer);
        observer.observe=(target)=>{if(target.matches?.('button[data-session-id]')){
          window.modeObserver.markObservers.add(observer);}return observe(target)};
        observer.disconnect=()=>{window.modeObserver.closedObservers.add(observer);return disconnect()};
        return observer};
      window.IntersectionObserver.prototype=original.prototype;
      return true;})()`
  );
}

/** Release the probe and return to an inert demo view after this case. */
async function restoreModeFixture(): Promise<void> {
  servedSnapshot = snapshot;
  await browser(
    'eval',
    `(()=>{const metrics=window.modeObserver;
      if(metrics)window.IntersectionObserver=metrics.original;
      const demo=[...document.querySelectorAll('.data-mode button')]
        .find((button)=>button.textContent?.includes('Demo data'));
      if(demo?.getAttribute('aria-pressed')==='false')demo.click();})()`
  );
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

    await browser('find', 'role', 'button', 'click', '--name', 'Demo data · 120 repositories', '--exact');
    await browser(
      'wait',
      '--fn',
      'document.querySelector(".source-health")?.textContent?.includes("Demo data — no live connections")'
    );
    await waitForSinkCount(0);
    const demo = await browserJson(MODE_VIEW_EXPRESSION, ModeViewSchema);
    expect(demo.workspace).toContain('leynos');
    expect(demo.connection).toContain('Demo data — no live connections');
    expect(demo.mark).toContain('Synthetic');
    expect(demo.mark).not.toContain('Live source task');
    await installObserverProbe();

    await browser('find', 'role', 'button', 'click', '--name', 'Live · leynos', '--exact');
    await browser('wait', '--fn', LIVE_CONNECTED_PREDICATE);
    await browser('wait', '--fn', 'window.modeObserver?.markObservers.size >= 2');
    await waitForSinkCount(1);
    const resumed = await browserJson(MODE_VIEW_EXPRESSION, ModeViewSchema);
    expect(resumed.connection).toContain('Connected');
    expect(resumed.mark).toContain('Live source task');
    await browser('eval', 'window.modeObserver.captured=new Set(window.modeObserver.markObservers);true');
    await browser('find', 'role', 'button', 'click', '--name', 'Demo data · 120 repositories', '--exact');
    await browser(
      'wait',
      '--fn',
      'Array.from(window.modeObserver?.captured ?? []).every((observer)=>window.modeObserver.closedObservers.has(observer))'
    );
    await waitForSinkCount(0);
  } finally {
    await restoreModeFixture();
  }
}

/** Start the owned loopback fixture and its uniquely named Chromium session. */
async function startBrowserFixture(): Promise<void> {
  server = Bun.serve({hostname: '127.0.0.1', port: 0, fetch: fixtureResponse});
  await browser('open', String(server.url));
  await browser('set', 'viewport', '1280', '1200');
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

/** Read the cut-out pseudo-element for one marked control. */
async function readCutout(selector: string) {
  return browserJson(
    `(()=>{
      const mark=document.querySelector(${JSON.stringify(selector)});
      if(!mark)throw new Error('Missing non-default PR target control');
      const pseudo=getComputedStyle(mark,'::after');
      const edge=getComputedStyle(mark).getPropertyValue('--mark-cutout-edge').trim()||'#71816f';
      const probe=document.createElement('span');
      probe.style.color=edge;
      document.body.append(probe);
      const edgeRgb=getComputedStyle(probe).color;
      probe.remove();
      const top=parseFloat(pseudo.top),right=parseFloat(pseudo.right);
      return {content:pseudo.content,width:parseFloat(pseudo.width)||0,
        height:parseFloat(pseudo.height)||0,position:pseudo.position,
        top:Number.isFinite(top)?top:null,right:Number.isFinite(right)?right:null,
        edgeRgb,backgroundImage:pseudo.backgroundImage};
    })()`,
    CutoutStyleSchema
  );
}

/** Verify the top-right non-default PR target cut-out appears only on compact and larger views. */
async function verifyPrTargetCutoutDensities(): Promise<void> {
  const markSelector = 'button.session-mark[data-non-default-pr-target="true"]';
  const overview = await readCutout(markSelector);
  expect(overview.content).toBe('none');

  for (const density of ['compact', 'balanced', 'roomy', 'comfortable'] as const) {
    await browser('select', 'select[aria-label="Mark density"]', density);
    const cutout = await readCutout(markSelector);
    expect(cutout.content).not.toBe('none');
    expect(cutout.width).toBeGreaterThan(0);
    expect(cutout.height).toBeGreaterThan(0);
    expect(cutout.position).toBe('absolute');
    if (cutout.top === null || cutout.right === null) {
      throw new Error('Expected a numeric cut-out corner');
    }
    expect(cutout.top).toBeLessThanOrEqual(0);
    expect(cutout.right).toBeLessThanOrEqual(0);
    expect(cutout.backgroundImage).toContain(cutout.edgeRgb);
  }

  await browser('find', 'role', 'button', 'click', '--name', 'List', '--exact');
  const listItem = await readCutout('button.session-list-item[data-non-default-pr-target="true"]');
  expect(listItem.content).not.toBe('none');
  expect(listItem.width).toBeGreaterThan(0);
  expect(listItem.height).toBeGreaterThan(0);
  expect(listItem.position).toBe('absolute');
  expect(listItem.top).toBe(0);
  expect(listItem.right).toBe(0);
  expect(listItem.backgroundImage).toContain(listItem.edgeRgb);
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
    'shows the top-right non-default PR target cut-out only on compact and larger densities',
    verifyPrTargetCutoutDensities,
    240_000
  );

  it('scrolls the table pane horizontally with and without a docked inspector', async () => {
    const closed = await measureScrollPane();
    expect(closed.page).toBe(closed.viewport);
    expect(closed.content).toBeGreaterThan(closed.width);
    expect(closed.left).toBeGreaterThan(0);
    await browser('eval', "document.querySelector('button.session-mark').click()");
    const docked = await measureScrollPane();
    expect(docked.page).toBe(docked.viewport);
    expect(docked.width).toBeLessThan(closed.width);
    expect(docked.left).toBeGreaterThan(0);
    await assertDockedGeometry();
  }, 240_000);

  it('hides a selected planning mark beneath the sticky repository column', async () => {
    await browser('eval', "document.querySelector('button.session-mark').click()");
    const state = await browserJson(
      `(()=>{
      const mark=document.querySelector('button.session-mark');
      const pane=document.querySelector('.board-scroll');
      const heading=document.querySelector('.repository-name');const before=heading.getBoundingClientRect().left;
      pane.scrollLeft=80;
      const rect=mark.getBoundingClientRect();
      const top=document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2);
      return {covered:Boolean(top?.closest('.repository-name')),
        headingShift:heading.getBoundingClientRect().left-before,
        padding:getComputedStyle(document.querySelector('.board-banks')).paddingInlineStart};
    })()`,
      StickyMarkSchema
    );
    expect(state.covered).toBe(true);
    expect(Math.abs(state.headingShift)).toBeLessThan(0.5);
    expect(state.padding).toBe('0px');
  }, 240_000);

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

  it('closes live observation in demo mode and resumes it on return', verifyLiveDemoLiveSwitch, 240_000);
});
