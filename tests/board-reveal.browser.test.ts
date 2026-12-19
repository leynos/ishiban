/** @file Verify selected-task reveal against real Chromium scrollport geometry. */
import {afterAll, beforeAll, beforeEach, describe, expect, it} from 'bun:test';
import {Schema} from 'effect';
import {createDemoSnapshot} from '../src/demo';
import {REVEAL_LEFT_MARGIN_PX, REVEAL_RIGHT_MARGIN_PX} from '../src/ui/reveal-selected-mark';
import {REVEAL_SETTLED_PREDICATE} from './board-layout-probes';
import {createBrowserSession, openBrowserAtBoardViewport} from './browser-session';
import {boardFixtureResponse} from './fixture-boundaries';
import {isBrowserEnabled} from './native-browser-environment';

const {browser, browserJson} = createBrowserSession(`ishiban-reveal-${process.pid}`);
const snapshot = createDemoSnapshot();
const sinks = new Set<ReadableStreamDefaultController<Uint8Array>>();
let server: ReturnType<typeof Bun.serve> | undefined;

const ScrollportSchema = Schema.Struct({
  scrollLeft: Schema.Number,
  maxScrollLeft: Schema.Number,
  markRight: Schema.Number,
  clientRight: Schema.Number,
  outerRight: Schema.Number
});
const RetargetSchema = Schema.Struct({
  calls: Schema.Number,
  lastBehaviour: Schema.String,
  markLeft: Schema.Number,
  markRight: Schema.Number,
  stickyRight: Schema.Number,
  clientRight: Schema.Number
});
const StickyRevealSchema = Schema.Struct({
  scrollLeft: Schema.Number,
  markLeft: Schema.Number,
  stickyRight: Schema.Number,
  clientRight: Schema.Number
});
const MotionRevealSchema = Schema.Struct({
  behaviour: Schema.String,
  markRight: Schema.Number,
  clientRight: Schema.Number
});

const SELECTED_SCROLLPORT = `(()=>{
  const pane=document.querySelector('.board-scroll');
  const mark=document.querySelector('button.session-mark[aria-pressed="true"]');
  const rect=pane.getBoundingClientRect();
  return {scrollLeft:pane.scrollLeft,maxScrollLeft:pane.scrollWidth-pane.clientWidth,
    markRight:mark.getBoundingClientRect().right,
    clientRight:rect.left+pane.clientLeft+pane.clientWidth,outerRight:rect.right};
})()`;

/** Start the independent board fixture used for actual Chromium geometry. */
async function startRevealFixture(): Promise<void> {
  server = Bun.serve({
    hostname: '127.0.0.1',
    port: 0,
    fetch: (request) => boardFixtureResponse(new URL(request.url).pathname, () => snapshot, sinks)
  });
  await openBrowserAtBoardViewport(browser, String(server.url));
}

/** Restore a fresh board and open its docked inspector before each probe. */
async function prepareRevealBoard(): Promise<void> {
  await browser('reload');
  await browser('wait', '--fn', 'document.querySelectorAll("button.session-mark").length > 10');
  await browser('select', 'select[aria-label="Mark density"]', 'comfortable');
  await browser('eval', "document.querySelector('button.session-mark').click()");
}

/** Close the browser before stopping the SSE fixture and clearing its sinks. */
async function closeRevealFixture(): Promise<void> {
  try {
    await browser('close');
  } finally {
    await server?.stop(true);
    sinks.clear();
  }
}

/** Register the real-browser motion preference case under the shared fixture. */
function registerReducedMotionCase(): void {
  it('uses automatic scrolling when Chromium requests reduced motion', async () => {
    await browser('set', 'media', 'light', 'reduced-motion');
    try {
      await browser('wait', '--fn', 'matchMedia("(prefers-reduced-motion: reduce)").matches');
      await browser(
        'eval',
        `(()=>{
          const pane=document.querySelector('.board-scroll');
          pane.style.width='480px';pane.scrollLeft=0;
          const clientRight=pane.getBoundingClientRect().left+pane.clientLeft+pane.clientWidth;
          const target=[...document.querySelectorAll('button.session-mark')]
            .find((mark)=>mark.getBoundingClientRect().left>clientRight+100);
          if(!target)throw new Error('No obscured mark for reduced-motion reveal');
          window.motionCalls=[];
          const nativeScroll=pane.scrollTo.bind(pane);
          pane.scrollTo=(options)=>{window.motionCalls.push(options);nativeScroll(options);};
          target.click();
        })()`
      );
      await browser('wait', '--fn', '(window.motionCalls?.length??0)>0');
      const result = await browserJson(
        `(()=>{
          const pane=document.querySelector('.board-scroll');
          const mark=document.querySelector('button.session-mark[aria-pressed="true"]');
          return {behaviour:window.motionCalls.at(-1)?.behavior??'',
            markRight:mark.getBoundingClientRect().right,
            clientRight:pane.getBoundingClientRect().left+pane.clientLeft+pane.clientWidth};
        })()`,
        MotionRevealSchema
      );
      expect(result.behaviour).toBe('auto');
      expect(result.markRight).toBeLessThanOrEqual(result.clientRight + 1);
    } finally {
      await browser('set', 'media', 'light');
    }
  }, 240_000);
}

const MovingBankSetupSchema = Schema.Struct({
  stickyBefore: Schema.Number,
  stickyAfter: Schema.Number,
  paneLeft: Schema.Number,
  scrollBefore: Schema.Number
});
const MovingBankRevealedSchema = Schema.Struct({
  scrollLeft: Schema.Number,
  stickyLeft: Schema.Number,
  stickyRight: Schema.Number,
  markLeft: Schema.Number,
  markRight: Schema.Number,
  clientRight: Schema.Number
});

/** Verify a later Comfortable panorama bank's repository cell moves before pinning and clears the revealed mark. */
async function verifyMovingBankReveal(): Promise<void> {
  await browser('select', 'select[aria-label="Mark density"]', 'comfortable');
  await browser('wait', '--fn', "document.querySelector('.board-banks')?.dataset.bankCount === '3'");
  const setup = await browserJson(
    `(()=>{
      const pane=document.querySelector('.board-scroll');
      const bank=document.querySelectorAll('.board-bank')[1];
      if(!pane||!bank)throw new Error('Expected at least two panorama banks');
      const sticky=bank.querySelector('.repository-name');
      const marks=[...bank.querySelectorAll('button.session-mark')];
      if(!sticky||marks.length===0)throw new Error('Expected sticky cell and marks in second bank');
      const pr=pane.getBoundingClientRect();
      const stickyBefore=sticky.getBoundingClientRect().left;
      pane.scrollLeft=Math.max(120,stickyBefore-pr.left-120);
      const stickyAfter=sticky.getBoundingClientRect().left;
      marks.sort((a,b)=>b.getBoundingClientRect().right-a.getBoundingClientRect().right);
      marks[0].click();
      return {stickyBefore,stickyAfter,paneLeft:pr.left,scrollBefore:pane.scrollLeft};
    })()`,
    MovingBankSetupSchema
  );
  expect(setup.stickyAfter).toBeLessThan(setup.stickyBefore);
  expect(setup.stickyAfter).toBeGreaterThan(setup.paneLeft + 1);

  await browser('wait', '--fn', REVEAL_SETTLED_PREDICATE);
  const revealed = await browserJson(
    `(()=>{
      const pane=document.querySelector('.board-scroll');
      const mark=document.querySelector('button.session-mark[aria-pressed="true"]');
      const sticky=mark?.closest('tr')?.querySelector('.repository-name');
      if(!pane||!mark||!sticky)throw new Error('Missing revealed mark or sticky cell');
      const pr=pane.getBoundingClientRect(),mr=mark.getBoundingClientRect(),sr=sticky.getBoundingClientRect();
      return {scrollLeft:pane.scrollLeft,stickyLeft:sr.left,stickyRight:sr.right,
        markLeft:mr.left,markRight:mr.right,clientRight:pr.left+pane.clientLeft+pane.clientWidth};
    })()`,
    MovingBankRevealedSchema
  );
  expect(revealed.scrollLeft).toBeGreaterThan(setup.scrollBefore);
  expect(Math.abs(revealed.stickyLeft - setup.paneLeft)).toBeLessThanOrEqual(1);
  expect(revealed.markLeft).toBeGreaterThanOrEqual(revealed.stickyRight - 1);
  expect(revealed.markRight).toBeLessThanOrEqual(revealed.clientRight + 1);
}

describe.skipIf(!isBrowserEnabled)('selected mark scrollport reveal', () => {
  beforeAll(startRevealFixture, 75_000);
  beforeEach(prepareRevealBoard, 50_000);
  afterAll(closeRevealFixture, 35_000);

  it('reveals a selection clipped by a classic vertical scrollbar with right margin', async () => {
    const before = await browserJson(
      `(()=>{
        const pane=document.querySelector('.board-scroll');
        pane.style.width='480px';pane.style.height='220px';
        pane.style.overflow='auto';pane.style.scrollbarGutter='stable';
        const rect=pane.getBoundingClientRect();
        const clientRight=rect.left+pane.clientLeft+pane.clientWidth;
        const marks=[...document.querySelectorAll('button.session-mark')];
        const target=marks.find((mark)=>{
          const right=mark.getBoundingClientRect().right;
          return right>clientRight+50;
        });
        if(!target)throw new Error('No mark beyond the scrollport right edge');
        pane.scrollLeft+=target.getBoundingClientRect().right-clientRight-4;
        target.click();
        return {scrollLeft:pane.scrollLeft,maxScrollLeft:pane.scrollWidth-pane.clientWidth,
          markRight:target.getBoundingClientRect().right,clientRight,
          outerRight:rect.right};
      })()`,
      ScrollportSchema
    );
    expect(before.outerRight - before.clientRight).toBeGreaterThan(4);
    expect(before.markRight).toBeGreaterThan(before.clientRight);
    expect(before.markRight).toBeLessThanOrEqual(before.outerRight);
    await browser(
      'wait',
      '--fn',
      `(()=>{
      const p=document.querySelector('.board-scroll');
      const m=document.querySelector('button.session-mark[aria-pressed="true"]');
      return m.getBoundingClientRect().right<=p.getBoundingClientRect().left+p.clientLeft+p.clientWidth-${REVEAL_RIGHT_MARGIN_PX - 1};
    })()`
    );
    const after = await browserJson(SELECTED_SCROLLPORT, ScrollportSchema);
    expect(after.scrollLeft).toBeGreaterThan(before.scrollLeft);
    expect(after.scrollLeft).toBeLessThan(after.maxScrollLeft - 1);
    expect(after.markRight).toBeLessThanOrEqual(after.clientRight - REVEAL_RIGHT_MARGIN_PX + 1);
  }, 240_000);

  it('cancels an older smooth reveal when selection changes to a visible mark', async () => {
    await browser(
      'eval',
      `(()=>{
      const pane=document.querySelector('.board-scroll');
      pane.style.width='480px';pane.scrollLeft=0;
      const clientRight=pane.getBoundingClientRect().left+pane.clientLeft+pane.clientWidth;
      const marks=[...document.querySelectorAll('button.session-mark')];
      const visible=marks.find((mark)=>{
        const rect=mark.getBoundingClientRect();
        const sticky=mark.closest('tr').querySelector('.repository-name');
        return rect.left>sticky.getBoundingClientRect().right+10&&rect.right<clientRight-20;
      });
      const far=marks.find((mark)=>mark.getBoundingClientRect().left>clientRight+100);
      if(!visible||!far)throw new Error('Expected visible and far-right marks');
      window.retargetVisible=visible;window.retargetCalls=[];
      const nativeScroll=pane.scrollTo.bind(pane);
      pane.scrollTo=(options)=>{
        window.retargetCalls.push(options);
        if(options.behavior==='smooth'){
          window.finishReveal=()=>nativeScroll({left:options.left,behavior:'auto'});
        }else{
          window.finishReveal=undefined;
          nativeScroll(options);
        }
      };
      far.click();
    })()`
    );
    await browser('wait', '--fn', '(window.retargetCalls?.length??0)===1');
    await browser('eval', 'window.retargetVisible.click()');
    await browser('wait', '--fn', 'window.retargetVisible.getAttribute("aria-pressed")==="true"');
    // Keep the first movement pending across browser command round trips.
    await browser('eval', 'window.finishReveal?.()');
    const result = await browserJson(
      `(()=>{
        const pane=document.querySelector('.board-scroll'),mark=window.retargetVisible;
        const sticky=mark.closest('tr').querySelector('.repository-name');
        const rect=pane.getBoundingClientRect();
        return {calls:window.retargetCalls.length,
          lastBehaviour:window.retargetCalls.at(-1)?.behavior??'',
          markLeft:mark.getBoundingClientRect().left,markRight:mark.getBoundingClientRect().right,
          stickyRight:sticky.getBoundingClientRect().right,
          clientRight:rect.left+pane.clientLeft+pane.clientWidth};
      })()`,
      RetargetSchema
    );
    expect(result.calls).toBeGreaterThan(1);
    expect(result.lastBehaviour).toBe('auto');
    expect(result.markLeft).toBeGreaterThanOrEqual(result.stickyRight - 1);
    expect(result.markRight).toBeLessThanOrEqual(result.clientRight + 1);
  }, 240_000);

  it('reveals a replacement selection hidden beneath the sticky repository column', async () => {
    const before = await browserJson(
      `(()=>{
        const pane=document.querySelector('.board-scroll');pane.style.width='480px';
        pane.scrollTo({left:0,behavior:'instant'});
        const clientRight=pane.getBoundingClientRect().left+pane.clientLeft+pane.clientWidth;
        const target=[...document.querySelectorAll('button.session-mark')].find((mark)=>{
          const sticky=mark.closest('tr').querySelector('.repository-name');
          const left=mark.getBoundingClientRect().left;
          return left>sticky.getBoundingClientRect().right+70&&left<clientRight;
        });
        if(!target)throw new Error('No mark available for sticky-column overlap');
        const sticky=target.closest('tr').querySelector('.repository-name');
        pane.scrollLeft=target.getBoundingClientRect().left-sticky.getBoundingClientRect().right+24;
        target.click();
        return {scrollLeft:pane.scrollLeft,markLeft:target.getBoundingClientRect().left,
          stickyRight:sticky.getBoundingClientRect().right,clientRight};
      })()`,
      StickyRevealSchema
    );
    expect(before.scrollLeft).toBeGreaterThan(0);
    expect(before.markLeft).toBeLessThan(before.stickyRight);
    await browser(
      'wait',
      '--fn',
      `(()=>{
        const mark=document.querySelector('button.session-mark[aria-pressed="true"]');
        const sticky=mark.closest('tr').querySelector('.repository-name');
        return mark.getBoundingClientRect().left>=sticky.getBoundingClientRect().right+${REVEAL_LEFT_MARGIN_PX - 1};
      })()`
    );
    const after = await browserJson(
      `(()=>{
        const pane=document.querySelector('.board-scroll');
        const mark=document.querySelector('button.session-mark[aria-pressed="true"]');
        const sticky=mark.closest('tr').querySelector('.repository-name');
        return {scrollLeft:pane.scrollLeft,markLeft:mark.getBoundingClientRect().left,
          stickyRight:sticky.getBoundingClientRect().right,
          clientRight:pane.getBoundingClientRect().left+pane.clientLeft+pane.clientWidth};
      })()`,
      StickyRevealSchema
    );
    expect(after.scrollLeft).toBeLessThan(before.scrollLeft);
    expect(after.markLeft).toBeGreaterThanOrEqual(after.stickyRight + REVEAL_LEFT_MARGIN_PX - 1);
    expect(after.markLeft).toBeLessThan(after.clientRight);
  }, 240_000);

  registerReducedMotionCase();

  it(
    'moves a later Comfortable panorama bank repository cell before pinning and clears the revealed mark',
    verifyMovingBankReveal,
    240_000
  );
});
