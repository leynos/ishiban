/** @file Verify portalled task tooltip placement and styling in real Chromium. */
import {describe, expect, it} from 'bun:test';
import {createDemoSnapshot} from '../src/demo';
import {boardBrowser} from './board-browser-driver';
import {BROWSER_SUITE_TIMEOUTS, boardBrowserSuite, type BoardBrowserSuite} from './board-browser-suite';
import {isBrowserEnabled} from './native-browser-environment';

const browser = boardBrowser(`ishiban-tooltip-${process.pid}`);
const snapshot = createDemoSnapshot();
const MARK = 'button.session-mark:not(.session-mark--empty)';
const TOOLTIP_OPEN = 'document.querySelector(".task-tooltip") !== null';
const TOOLTIP_CLOSED = 'document.querySelector(".task-tooltip") === null';
const PRESENTATIONS = [
  ['Panorama', 'panorama'],
  ['Matrix', 'matrix']
] as const;
const DENSITIES = ['overview', 'compact', 'balanced', 'roomy', 'comfortable'] as const;
let suite: BoardBrowserSuite;

/** Measure whether the open tooltip overlaps, is on top of, and stays inside the viewport. */
function overlapExpression(probe: string, layer: string): string {
  return `(()=>{
    const tip=document.querySelector('.task-tooltip');const box=tip.getBoundingClientRect();
    const probeNode=document.querySelector(${JSON.stringify(`#${probe}`)});
    const layerRect=document.querySelector(${JSON.stringify(layer)}).getBoundingClientRect();
    const overlapLeft=Math.max(box.left,layerRect.left), overlapTop=Math.max(box.top,layerRect.top);
    const overlapRight=Math.min(box.right,layerRect.right), overlapBottom=Math.min(box.bottom,layerRect.bottom);
    const overlap=overlapRight>overlapLeft&&overlapBottom>overlapTop;
    const at=overlap?document.elementFromPoint((overlapLeft+overlapRight)/2,(overlapTop+overlapBottom)/2):null;
    return {side:tip.getAttribute('data-side'),overlap,
      topmost:overlap?tip.contains(at)||at===tip:false,
      inside:box.left>=0&&box.top>=0&&box.right<=innerWidth&&box.bottom<=innerHeight,
      hasProbe:Boolean(probeNode)};})()`;
}

interface TooltipBox {
  readonly left: number;
  readonly top: number;
  readonly right: number;
  readonly bottom: number;
  readonly width: number;
  readonly zIndex: number;
  readonly inScroll: boolean;
  readonly parentIsBody: boolean;
}

/** Return the open tooltip's box, stacking level and portal ancestry. */
async function tooltipBox(): Promise<TooltipBox> {
  return browser.json(
    `(()=>{const tip=document.querySelector('.task-tooltip');const box=tip.getBoundingClientRect();
      return {left:box.left,top:box.top,right:box.right,bottom:box.bottom,width:box.width,
        zIndex:Number.parseInt(getComputedStyle(tip).zIndex,10),
        inScroll:Boolean(tip.closest('.board-scroll')),
        parentIsBody:tip.parentElement?.parentElement === document.body};})()`
  );
}

/** Hover the first mark and wait for its delayed tooltip. */
async function hoverOpen(): Promise<void> {
  await browser.run('hover', MARK);
  await browser.run('wait', '--fn', TOOLTIP_OPEN);
}

/** Run one in-page probe setup, then hover the identified mark and wait for its tooltip. */
async function openProbe(id: string, setup: string): Promise<void> {
  await browser.run('eval', setup);
  await browser.run('hover', `#${id}`);
  await browser.run('wait', '--fn', TOOLTIP_OPEN);
}

/** Select the first task, then reopen its tooltip after a real pointer leave. */
async function selectTaskAndReopen(): Promise<void> {
  await browser.run('find', 'role', 'button', 'click', '--name', 'Synthetic planning task 01');
  // Radix reopens on pointermove only after pointerleave clears its move flag.
  await browser.run('hover', '.board-heading h1');
  await hoverOpen();
}

/** Assert the open tooltip is inside the given viewport and above the board layers. */
async function expectContainedTooltip(width = 1280, height = 1200): Promise<void> {
  const box = await tooltipBox();
  expect(box.inScroll).toBe(false);
  expect(box.parentIsBody).toBe(true);
  expect(box.zIndex).toBe(40);
  expect(box.width).toBeGreaterThan(0);
  expect(box.left).toBeGreaterThanOrEqual(0);
  expect(box.top).toBeGreaterThanOrEqual(0);
  expect(box.right).toBeLessThanOrEqual(width);
  expect(box.bottom).toBeLessThanOrEqual(height);
}

/** Reset to the demo board after a viewport or mode change. */
async function reloadBoard(width: number, height: number): Promise<void> {
  await browser.run('set', 'viewport', String(width), String(height));
  await browser.run('reload');
  await browser.run('wait', '--fn', 'document.querySelectorAll(".session-mark").length > 10');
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

/** Close the open tooltip and wait for its content to unmount. */
async function closeTooltip(): Promise<void> {
  await browser.run('press', 'Escape');
  await browser.run('wait', '--fn', TOOLTIP_CLOSED);
}

/** Close the open tooltip, then the inspector, waiting for each removal. */
async function closeTooltipThenInspector(): Promise<void> {
  await closeTooltip();
  await browser.run('press', 'Escape');
  await browser.run('wait', '--fn', 'document.querySelector(".session-inspector") === null');
}

/** Select the demo planning task and wait for its docked inspector. */
async function selectTask(): Promise<void> {
  await browser.run('find', 'role', 'button', 'click', '--name', 'Synthetic planning task 01');
  await browser.run('wait', '--fn', 'document.querySelector(".session-inspector") !== null');
}

/** Assert the open tooltip overlaps and covers the layer, and returns its side. */
async function expectTooltipCovers(probe: string, layer: string): Promise<string> {
  const result = await browser.json<{
    side: string;
    overlap: boolean;
    topmost: boolean;
    inside: boolean;
    hasProbe: boolean;
  }>(overlapExpression(probe, layer));
  expect(result.hasProbe).toBe(true);
  expect(result.overlap).toBe(true);
  expect(result.topmost).toBe(true);
  expect(result.inside).toBe(true);
  return result.side;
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

/** Prove collision padding keeps the tooltip inside the right and left edges. */
async function verifyEdgeCollision(): Promise<void> {
  await openProbe(
    'edge-probe',
    `(()=>{const pane=document.querySelector('.board-scroll');pane.scrollLeft=pane.scrollWidth;
      const marks=[...document.querySelectorAll('button.session-mark')]
        .filter((mark)=>{const box=mark.getBoundingClientRect();return box.width>0&&box.right<innerWidth&&box.right>innerWidth-160;});
      const nearest=marks.toSorted((a,b)=>b.getBoundingClientRect().right-a.getBoundingClientRect().right)[0];
      nearest.id='edge-probe';return true;})()`
  );
  const rightEdge = await tooltipBox();
  expect(rightEdge.right).toBeLessThanOrEqual(1280 - 8 + 0.5);
  expect(rightEdge.left).toBeGreaterThanOrEqual(8 - 0.5);
  expect(await browser.json<string>('document.querySelector(".task-tooltip").getAttribute("data-side")')).toBe('top');

  // The same inspector-adjacent mark must still fit once the dock is closed.
  await selectTask();
  await closeTooltipThenInspector();
  await browser.run('hover', '#edge-probe');
  await browser.run('wait', '--fn', TOOLTIP_OPEN);
  const closedDock = await tooltipBox();
  expect(closedDock.right).toBeLessThanOrEqual(1280 - 8 + 0.5);
  expect(closedDock.left).toBeGreaterThanOrEqual(8 - 0.5);

  await closeTooltip();
  await browser.run('eval', 'document.querySelector(".board-scroll").scrollLeft=0');
  await browser.run('hover', '.board-heading h1');
  await hoverOpen();
  const leftEdge = await tooltipBox();
  expect(leftEdge.left).toBeGreaterThanOrEqual(8 - 0.5);
  expect(leftEdge.right).toBeLessThanOrEqual(1280);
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
        const task=pulse.parentElement;const p=pulse.getBoundingClientRect();
        // Layout geometry ignores the mark's hover transform; only the tooltip may change it.
        window.tipPulse={pulseWidth:p.width,pulseHeight:p.height,taskWidth:task.offsetWidth,taskHeight:task.offsetHeight,
          taskLeft:task.offsetLeft,taskTop:task.offsetTop,tooltipOpen:document.querySelector('.task-tooltip')!==null};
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

  it('portals content outside the scroll pane without moving table geometry', verifyPortalAndGeometry, 240_000);

  it('covers the docked inspector at their real overlap', verifyInspectorLayering, 240_000);

  it('flips placement at the top edge and covers the sticky column', verifyStickyLayeringAndFlip, 240_000);

  it('keeps collision padding at the left and right edges', verifyEdgeCollision, 240_000);

  it('closes on ancestor scroll and reopens inside the viewport', verifyScrollClosure, 240_000);

  it('keeps an open tooltip through a live update and bounds the pulse', verifyPulseWithTooltip, 240_000);

  it('dismisses the tooltip before the inspector on Escape', verifyEscapeLayering, 240_000);

  it('keeps semantic tokens and bounds in every density and presentation', verifyDensities, 240_000);

  it('stays inside narrow viewports with the inspector open and closed', verifyNarrowViewports, 300_000);
});
