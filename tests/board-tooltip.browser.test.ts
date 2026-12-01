/** @file Verify portalled task tooltip placement and styling in real Chromium. */
import {beforeEach, describe, expect, it} from 'bun:test';
import {createDemoSnapshot} from '../src/demo';
import {boardBrowser} from './board-browser-driver';
import {BROWSER_SUITE_TIMEOUTS, boardBrowserSuite, type BoardBrowserSuite} from './board-browser-suite';
import {MARK, TOOLTIP_CLOSED, TOOLTIP_OPEN, tooltipBrowserHelpers} from './tooltip-browser-helpers';
import {isBrowserEnabled} from './native-browser-environment';

const browser = boardBrowser(`ishiban-tooltip-${process.pid}`);
const snapshot = createDemoSnapshot();
const PRESENTATIONS = [
  ['Panorama', 'panorama'],
  ['Matrix', 'matrix']
] as const;
const DENSITIES = ['overview', 'compact', 'balanced', 'roomy', 'comfortable'] as const;
const {
  tooltipBox,
  hoverOpen,
  closeTooltip,
  selectTask,
  closeTooltipThenInspector,
  expectContainedTooltip,
  reloadBoard,
  openProbe,
  expectTooltipCovers
} = tooltipBrowserHelpers(browser);
let suite: BoardBrowserSuite;

/** Select the first task, then reopen its tooltip after a real pointer leave. */
async function selectTaskAndReopen(): Promise<void> {
  await browser.run('find', 'role', 'button', 'click', '--name', 'Synthetic planning task 01');
  // Radix reopens on pointermove only after pointerleave clears its move flag.
  await browser.run('hover', '.board-heading h1');
  await hoverOpen();
}

/** Portal the tooltip outside the scroll pane without moving table geometry. */
async function verifyPortalAndGeometry(): Promise<void> {
  const geometryExpression = `(()=>{const table=document.querySelector('.repository-table');
    const row=table.querySelector('tbody tr').getBoundingClientRect();
    const mark=document.querySelector('${MARK}');
    return {width:row.width,height:row.height,markX:mark.offsetLeft,markY:mark.offsetTop,
      columns:table.querySelectorAll('thead tr:first-child th').length};})()`;
  const before = await browser.json<{width: number; height: number; markX: number; markY: number; columns: number}>(
    geometryExpression
  );
  await hoverOpen();
  const opened = await browser.json<{
    described: boolean;
    nativeTitle: boolean;
    width: number;
    height: number;
    markX: number;
    markY: number;
    columns: number;
  }>(`(()=>{const mark=document.querySelector('${MARK}');
    return {...${geometryExpression},described:mark.hasAttribute('aria-describedby'),
      nativeTitle:mark.hasAttribute('title')};})()`);
  expect(opened.described).toBe(true);
  expect(opened.nativeTitle).toBe(false);
  expect(opened.columns).toBe(6);
  expect(Math.abs(opened.width - before.width)).toBeLessThan(0.5);
  expect(Math.abs(opened.height - before.height)).toBeLessThan(0.5);
  expect(opened.markX).toBe(before.markX);
  expect(opened.markY).toBe(before.markY);
  await expectContainedTooltip();
}

/** Assert the open tooltip keeps the eight-pixel horizontal viewport inset. */
async function expectHorizontalInset(width = 1280): Promise<void> {
  const box = await tooltipBox();
  expect(box.left).toBeGreaterThanOrEqual(8 - 0.5);
  expect(box.right).toBeLessThanOrEqual(width - 8 + 0.5);
}

/** Prove the tooltip covers the docked inspector at their real overlap. */
async function verifyInspectorLayering(): Promise<void> {
  await selectTask();
  await openProbe(
    'inspector-probe',
    `(()=>{const pane=document.querySelector('.board-scroll');pane.scrollLeft=pane.scrollWidth;
      const inspector=document.querySelector('.session-inspector').getBoundingClientRect();
      const marks=[...document.querySelectorAll('button.session-mark')]
        .filter((mark)=>{const box=mark.getBoundingClientRect();return box.width>0&&box.right<inspector.left-4;});
      const nearest=marks.toSorted((a,b)=>b.getBoundingClientRect().right-a.getBoundingClientRect().right)[0];
      nearest.id='inspector-probe';return true;})()`
  );
  await expectTooltipCovers('inspector-probe', '.session-inspector');
  await expectHorizontalInset();
  const zIndex = await browser.json<{tooltip: number; inspector: number}>(
    `(()=>{const parse=(node)=>{const value=Number.parseInt(getComputedStyle(node).zIndex,10);
      return Number.isNaN(value)?0:value;};
      return {tooltip:parse(document.querySelector('.task-tooltip')),
        inspector:parse(document.querySelector('.session-inspector'))};})()`
  );
  expect(zIndex.tooltip).toBeGreaterThan(zIndex.inspector);
}

/** Prove a top-edge collision flips placement and the tooltip covers the sticky column. */
async function verifyStickyLayeringAndFlip(): Promise<void> {
  await reloadBoard(640, 300);
  await openProbe(
    'sticky-probe',
    `(()=>{const pane=document.querySelector('.board-scroll');pane.scrollLeft=512;
      const marks=[...document.querySelectorAll('button.session-mark')]
        .filter((mark)=>{const box=mark.getBoundingClientRect();return box.width>0&&box.left>=198&&box.left<330;});
      const nearest=marks.toSorted((a,b)=>a.getBoundingClientRect().top-b.getBoundingClientRect().top)[0];
      const absoluteTop=nearest.getBoundingClientRect().top+window.scrollY;
      window.scrollTo(0,Math.max(0,absoluteTop-40));
      nearest.id='sticky-probe';
      const heading=nearest.closest('tr').querySelector('.repository-name');
      heading.id='sticky-layer';return true;})()`
  );
  expect(await expectTooltipCovers('sticky-probe', '#sticky-layer')).toBe('bottom');
  const box = await tooltipBox();
  expect(box.bottom).toBeLessThanOrEqual(300);
  expect(300 - box.bottom).toBeGreaterThanOrEqual(8 - 0.5);
  await reloadBoard(1280, 1200);
}

/** Select a mark near the viewport bottom and keep its tooltip on screen. */
async function verifyBottomEdge(): Promise<void> {
  await reloadBoard(640, 300);
  await openProbe(
    'bottom-probe',
    `(()=>{const pane=document.querySelector('.board-scroll');
      const paneTop=pane.getBoundingClientRect().top+window.scrollY;
      window.scrollTo(0,Math.max(0,paneTop-40));pane.scrollLeft=512;
      const marks=[...document.querySelectorAll('button.session-mark')]
        .filter((mark)=>{const box=mark.getBoundingClientRect();
          if(!(box.width>0&&box.left>=198&&box.left<330&&box.bottom<innerHeight-4&&box.top>0))return false;
          const hit=document.elementFromPoint(box.left+box.width/2,box.top+box.height/2);
          return mark.contains(hit)||hit===mark;});
      const nearest=marks.toSorted((a,b)=>b.getBoundingClientRect().bottom-a.getBoundingClientRect().bottom)[0];
      nearest.id='bottom-probe';return true;})()`
  );
  const box = await tooltipBox();
  expect(box.left).toBeGreaterThanOrEqual(0);
  expect(box.top).toBeGreaterThanOrEqual(8 - 0.5);
  expect(box.bottom).toBeLessThanOrEqual(300 - 8 + 0.5);
  expect(box.right).toBeLessThanOrEqual(640);
  await reloadBoard(1280, 1200);
}

/** Read the horizontal insets and the inspector state for the open tooltip. */
const EDGE_STATE = `(()=>{const tip=document.querySelector('.task-tooltip');const box=tip.getBoundingClientRect();
  return {left:box.left,right:box.right,side:tip.getAttribute('data-side'),
    inspectorOpen:document.querySelector('.session-inspector')!==null};})()`;

/** Prove collision padding at the right edge in both inspector states, and at the left. */
async function verifyEdgeCollision(): Promise<void> {
  await selectTask();
  await openProbe(
    'edge-probe',
    `(()=>{const pane=document.querySelector('.board-scroll');pane.scrollLeft=pane.scrollWidth;
      const inspector=document.querySelector('.session-inspector').getBoundingClientRect();
      const marks=[...document.querySelectorAll('button.session-mark')]
        .filter((mark)=>{const box=mark.getBoundingClientRect();return box.width>0&&box.right<inspector.left-4;});
      const nearest=marks.toSorted((a,b)=>b.getBoundingClientRect().right-a.getBoundingClientRect().right)[0];
      window.__edgeFamily=nearest.getAttribute('data-family-id');
      nearest.id='edge-probe';return true;})()`
  );
  const docked = await browser.json<{left: number; right: number; side: string; inspectorOpen: boolean}>(EDGE_STATE);
  expect(docked.inspectorOpen).toBe(true);
  expect(docked.side).toBe('top');
  expect(docked.left).toBeGreaterThanOrEqual(8 - 0.5);
  expect(docked.right).toBeLessThanOrEqual(1280 - 8 + 0.5);

  // Re-measure the same family's mark once the dock is closed.
  await closeTooltip();
  await browser.run('press', 'Escape');
  await browser.run('wait', '--fn', 'document.querySelector(".session-inspector") === null');
  await browser.run(
    'eval',
    `(()=>{const family=window.__edgeFamily;
      const mark=[...document.querySelectorAll('button.session-mark')]
        .find((candidate)=>candidate.getAttribute('data-family-id')===family);
      mark.id='edge-probe';return Boolean(mark);})()`
  );
  await browser.run('hover', '#edge-probe');
  await browser.run('wait', '--fn', TOOLTIP_OPEN);
  const undocked = await browser.json<{left: number; right: number; side: string; inspectorOpen: boolean}>(EDGE_STATE);
  expect(undocked.inspectorOpen).toBe(false);
  expect(undocked.side).toBe('top');
  expect(undocked.left).toBeGreaterThanOrEqual(8 - 0.5);
  expect(undocked.right).toBeLessThanOrEqual(1280 - 8 + 0.5);

  await closeTooltip();
  await browser.run('eval', 'document.querySelector(".board-scroll").scrollLeft=0');
  await browser.run('hover', '.board-heading h1');
  await hoverOpen();
  await expectHorizontalInset();
}

/** Keep the tooltip readable until an ancestor scroll closes it, then reopen it. */
async function verifyScrollClosure(): Promise<void> {
  await browser.run('hover', '.board-heading h1');
  await hoverOpen();
  await expectContainedTooltip();

  await browser.run('eval', 'document.querySelector(".board-scroll").scrollLeft=120');
  await browser.run('wait', '--fn', TOOLTIP_CLOSED);

  await browser.run('eval', 'document.querySelector(".board-scroll").scrollLeft=0');
  await hoverOpen();
  await expectContainedTooltip();
}

/** Publish one observation and resolve its pulse against the owning task button. */
async function measurePulse(cursor: number): Promise<{
  pulseWidth: number;
  pulseHeight: number;
  pulseLeft: number;
  pulseTop: number;
  taskWidth: number;
  taskHeight: number;
  taskLeft: number;
  taskTop: number;
  tooltipOpen: boolean;
}> {
  await browser.run(
    'eval',
    `(()=>{window.tipPulse=null;window.tipObserver?.disconnect();
      window.tipObserver=new MutationObserver(()=>{
        const pulse=document.querySelector('[data-session-update-pulse="${cursor}"]');if(!pulse)return;
        const task=pulse.parentElement;
        // Layout boxes ignore both the hover transform and the pulse animation's scale.
        window.tipPulse={pulseWidth:pulse.offsetWidth,pulseHeight:pulse.offsetHeight,
          // These are relative to the task, which is the pulse's offset parent.
          pulseLeft:pulse.offsetLeft,pulseTop:pulse.offsetTop,
          taskWidth:task.offsetWidth,taskHeight:task.offsetHeight,
          taskLeft:task.offsetLeft,taskTop:task.offsetTop,
          tooltipOpen:document.querySelector('.task-tooltip')!==null};
      });
      window.tipObserver.observe(document.querySelector('.board-scroll'),{subtree:true,childList:true});
      return true;})()`
  );
  suite.fixture().publishObservation(cursor);
  await browser.run('wait', '--fn', 'window.tipPulse !== null');
  return browser.json('window.tipPulse');
}

/** Show that opening a tooltip changes neither the task geometry nor its pulse bounds. */
async function verifyPulseWithTooltip(): Promise<void> {
  const withoutTooltip = await measurePulse(snapshot.cursor + 1);
  expect(withoutTooltip.tooltipOpen).toBe(false);

  await browser.run('hover', '.board-heading h1');
  await hoverOpen();
  const withTooltip = await measurePulse(snapshot.cursor + 2);

  expect(withTooltip.tooltipOpen).toBe(true);
  expect(withTooltip.taskWidth).toBe(withoutTooltip.taskWidth);
  expect(withTooltip.taskHeight).toBe(withoutTooltip.taskHeight);
  expect(withTooltip.taskLeft).toBe(withoutTooltip.taskLeft);
  expect(withTooltip.taskTop).toBe(withoutTooltip.taskTop);
  expect(withTooltip.pulseWidth).toBe(withoutTooltip.pulseWidth);
  expect(withTooltip.pulseHeight).toBe(withoutTooltip.pulseHeight);
  expect(withTooltip.pulseLeft).toBe(withoutTooltip.pulseLeft);
  expect(withTooltip.pulseTop).toBe(withoutTooltip.pulseTop);
  expect(withTooltip.pulseLeft).toBeLessThanOrEqual(0);
  expect(withTooltip.pulseTop).toBeLessThanOrEqual(0);
  expect(withTooltip.pulseLeft + withTooltip.pulseWidth).toBeGreaterThanOrEqual(withTooltip.taskWidth);
  expect(withTooltip.pulseTop + withTooltip.pulseHeight).toBeGreaterThanOrEqual(withTooltip.taskHeight);
  expect(withTooltip.pulseWidth).toBeLessThanOrEqual(withTooltip.taskWidth * 1.5 + 8);
  expect(withTooltip.pulseHeight).toBeLessThanOrEqual(withTooltip.taskHeight * 1.5 + 8);
  expect(await browser.run('eval', TOOLTIP_OPEN)).toBe('true');
  await expectContainedTooltip();
}

/** Close only the tooltip on the first Escape, then the inspector on the second. */
async function verifyEscapeLayering(): Promise<void> {
  await selectTaskAndReopen();
  await closeTooltip();
  expect(await browser.run('eval', 'document.querySelector(".session-inspector") !== null')).toBe('true');

  await browser.run('press', 'Escape');
  await browser.run(
    'wait',
    '--fn',
    'document.querySelector(".session-inspector") === null && document.activeElement?.classList.contains("session-mark")'
  );
}

/** Check semantic tokens, wrapping bounds and placement at every density and presentation. */
async function verifyDensities(): Promise<void> {
  for (const [label, value] of PRESENTATIONS) {
    await browser.run('find', 'role', 'button', 'click', '--name', label, '--exact');
    await browser.run(
      'wait',
      '--fn',
      `document.querySelector('.ishiban-board').getAttribute('data-presentation') === '${value}'`
    );
    for (const density of DENSITIES) {
      await browser.run('select', 'select[aria-label="Mark density"]', density);
      await hoverOpen();
      const styles = await browser.json<{
        background: string;
        text: string;
        width: number;
        maxWidth: number;
        density: string;
        presentation: string;
      }>(
        `(()=>{const tip=document.querySelector('.task-tooltip');const s=getComputedStyle(tip);
          const board=document.querySelector('.ishiban-board');
          return {background:s.getPropertyValue('background-color'),text:s.getPropertyValue('color'),
            width:tip.getBoundingClientRect().width,maxWidth:Number.parseFloat(s.maxWidth),
            density:board.getAttribute('data-density'),presentation:board.getAttribute('data-presentation')};})()`
      );
      expect(styles.presentation).toBe(value);
      expect(styles.density).toBe(density);
      expect(styles.background).toBe('rgb(250, 249, 244)');
      expect(styles.text).toBe('rgb(23, 32, 28)');
      expect(styles.width).toBeLessThanOrEqual(styles.maxWidth + 0.5);
      await expectContainedTooltip();
      await closeTooltip();
      // Move the pointer off the mark so the next case generates a real pointermove.
      await browser.run('hover', '.board-heading h1');
    }
  }
  await browser.run('find', 'role', 'button', 'click', '--name', 'Panorama', '--exact');
  await browser.run('select', 'select[aria-label="Mark density"]', 'overview');
}

/** Keep the tooltip on screen at both supported narrow viewports, docked or not. */
async function verifyNarrowViewports(): Promise<void> {
  for (const width of [640, 900]) {
    await reloadBoard(width, 900);
    await hoverOpen();
    await expectContainedTooltip(width, 900);

    await selectTaskAndReopen();
    await expectContainedTooltip(width, 900);

    await closeTooltipThenInspector();
  }
  await reloadBoard(1280, 1200);
}

describe.skipIf(!isBrowserEnabled)('task tooltip in Chromium', () => {
  suite = boardBrowserSuite(snapshot, browser, BROWSER_SUITE_TIMEOUTS);

  beforeEach(async () => {
    await reloadBoard(1280, 1200);
  }, 60_000);

  it('portals content outside the scroll pane without moving table geometry', verifyPortalAndGeometry, 240_000);

  it('covers the docked inspector at their real overlap', verifyInspectorLayering, 240_000);

  it('flips placement at the top edge and covers the sticky column', verifyStickyLayeringAndFlip, 240_000);

  it('keeps a bottom-edge mark tooltip on screen', verifyBottomEdge, 240_000);

  it('keeps collision padding at the left and right edges', verifyEdgeCollision, 240_000);

  it('closes on ancestor scroll and reopens inside the viewport', verifyScrollClosure, 240_000);

  it('keeps an open tooltip through a live update and bounds the pulse', verifyPulseWithTooltip, 240_000);

  it('dismisses the tooltip before the inspector on Escape', verifyEscapeLayering, 240_000);

  it('keeps semantic tokens and bounds in every density and presentation', verifyDensities, 240_000);

  it('stays inside narrow viewports with the inspector open and closed', verifyNarrowViewports, 300_000);
});
