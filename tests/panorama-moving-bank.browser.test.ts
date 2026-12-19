/** @file Verify a later Comfortable panorama bank's repository cell moves before pinning and clears revealed marks. */
import {afterAll, beforeAll, describe, expect, it} from 'bun:test';
import {Schema} from 'effect';
import {createDemoSnapshot} from '../src/demo';
import {REVEAL_SETTLED_PREDICATE} from './board-layout-probes';
import {createBrowserSession, openBrowserAtBoardViewport} from './browser-session';
import {boardFixtureResponse} from './fixture-boundaries';
import {isBrowserEnabled} from './native-browser-environment';

const {browser, browserJson} = createBrowserSession(`ishiban-moving-bank-${process.pid}`);
const snapshot = createDemoSnapshot();
const sinks = new Set<ReadableStreamDefaultController<Uint8Array>>();
let server: ReturnType<typeof Bun.serve> | undefined;

const MovingBankSchema = Schema.Struct({
  stickyBefore: Schema.Number,
  stickyAfter: Schema.Number,
  paneLeft: Schema.Number,
  scrollBefore: Schema.Number
});

/** Select a right-edge mark inside the second Comfortable panorama bank. */
const MOVING_BANK_SETUP_PROBE = `(()=>{
  const pane=document.querySelector('.board-scroll');
  const banks=[...document.querySelectorAll('.board-bank')];
  const bank=banks[1];
  if(!pane||!bank)throw new Error('Expected at least two panorama banks');
  const sticky=bank.querySelector('.repository-name');
  const marks=[...bank.querySelectorAll('button.session-mark')];
  if(!sticky||marks.length===0)throw new Error('Expected sticky cell and marks in second bank');
  const pr=pane.getBoundingClientRect();
  const stickyBefore=sticky.getBoundingClientRect().left;
  pane.scrollLeft=Math.max(120,stickyBefore-pr.left-120);
  const stickyAfter=sticky.getBoundingClientRect().left;
  marks.sort((a,b)=>b.getBoundingClientRect().right-a.getBoundingClientRect().right);
  const target=marks[0];
  target.click();
  return {stickyBefore,stickyAfter,paneLeft:pr.left,scrollBefore:pane.scrollLeft};
})()`;

const SettledMovingBankSchema = Schema.Struct({
  scrollLeft: Schema.Number,
  stickyLeft: Schema.Number,
  stickyRight: Schema.Number,
  markLeft: Schema.Number,
  markRight: Schema.Number,
  clientRight: Schema.Number
});

const SETTLED_MOVING_BANK_PROBE = `(()=>{
  const pane=document.querySelector('.board-scroll');
  const mark=document.querySelector('button.session-mark[aria-pressed="true"]');
  const sticky=mark?.closest('tr')?.querySelector('.repository-name');
  if(!pane||!mark||!sticky)throw new Error('Missing revealed mark or sticky cell');
  const pr=pane.getBoundingClientRect(),mr=mark.getBoundingClientRect(),sr=sticky.getBoundingClientRect();
  return {scrollLeft:pane.scrollLeft,stickyLeft:sr.left,stickyRight:sr.right,
    markLeft:mr.left,markRight:mr.right,clientRight:pr.left+pane.clientLeft+pane.clientWidth};
})()`;

describe.skipIf(!isBrowserEnabled)('later Comfortable panorama bank reveal', () => {
  beforeAll(async () => {
    const eightyRepos = snapshot.sessions.filter((session) => Number(session.repoFullName?.slice(-3)) <= 80);
    const fixture = {...snapshot, sessions: eightyRepos};
    server = Bun.serve({
      hostname: '127.0.0.1',
      port: 0,
      fetch: (request) => boardFixtureResponse(new URL(request.url).pathname, () => fixture, sinks)
    });
    await openBrowserAtBoardViewport(browser, String(server.url));
  }, 75_000);

  afterAll(async () => {
    try {
      await browser('close');
    } finally {
      await server?.stop(true);
      sinks.clear();
    }
  }, 35_000);

  it('moves the later bank repository cell before pinning and keeps the revealed mark clear', async () => {
    await browser('reload');
    await browser('wait', '--fn', 'document.querySelectorAll(".session-mark").length > 10');
    await browser('select', 'select[aria-label="Mark density"]', 'comfortable');
    await browser('wait', '--fn', "document.querySelector('.board-banks')?.dataset.bankCount === '3'");

    const setup = await browserJson(MOVING_BANK_SETUP_PROBE, MovingBankSchema);
    expect(setup.stickyAfter).toBeLessThan(setup.stickyBefore);
    expect(setup.stickyAfter).toBeGreaterThan(setup.paneLeft + 1);

    await browser('wait', '--fn', REVEAL_SETTLED_PREDICATE);
    const revealed = await browserJson(SETTLED_MOVING_BANK_PROBE, SettledMovingBankSchema);
    expect(revealed.scrollLeft).toBeGreaterThan(setup.scrollBefore);
    expect(Math.abs(revealed.stickyLeft - setup.paneLeft)).toBeLessThanOrEqual(1);
    expect(revealed.markLeft).toBeGreaterThanOrEqual(revealed.stickyRight - 1);
    expect(revealed.markRight).toBeLessThanOrEqual(revealed.clientRight + 1);
  }, 240_000);
});
