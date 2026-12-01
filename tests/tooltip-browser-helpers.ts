/** @file Share tooltip measurement and probe helpers across the Chromium suites. */
import {expect} from 'bun:test';
import type {BoardBrowserDriver} from './board-browser-driver';

/** The first real task mark rendered by the demo board. */
export const MARK = 'button.session-mark:not(.session-mark--empty)';
/** Wait until Radix has mounted the portalled content. */
export const TOOLTIP_OPEN = 'document.querySelector(".task-tooltip") !== null';
/** Wait until no tooltip content is mounted. */
export const TOOLTIP_CLOSED = 'document.querySelector(".task-tooltip") === null';

/** One open tooltip's box, stacking level and portal ancestry. */
export interface TooltipBox {
  readonly left: number;
  readonly top: number;
  readonly right: number;
  readonly bottom: number;
  readonly width: number;
  readonly zIndex: number;
  readonly inScroll: boolean;
  readonly parentIsBody: boolean;
}

/** Build the in-page measurement of the tooltip against a probe mark and a layer. */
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

/** One measurement of the tooltip against a probe mark and a layer beneath it. */
export interface OverlapResult {
  readonly side: string;
  readonly overlap: boolean;
  readonly topmost: boolean;
  readonly inside: boolean;
  readonly hasProbe: boolean;
}

/**
 * Bind the shared tooltip measurements to one suite's browser driver.
 * @param browser Browser driver already bound to the suite's session name.
 * @returns Helpers that keep the metric logic out of every case body.
 * @example
 * const {hoverOpen, expectContainedTooltip} = tooltipBrowserHelpers(browser);
 */
export function tooltipBrowserHelpers(browser: BoardBrowserDriver) {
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

  /** Close the open tooltip and wait for its content to unmount. */
  async function closeTooltip(): Promise<void> {
    await browser.run('press', 'Escape');
    await browser.run('wait', '--fn', TOOLTIP_CLOSED);
  }

  /** Select the demo planning task and wait for its docked inspector. */
  async function selectTask(): Promise<void> {
    await browser.run('find', 'role', 'button', 'click', '--name', 'Synthetic planning task 01');
    await browser.run('wait', '--fn', 'document.querySelector(".session-inspector") !== null');
  }

  /** Close the open tooltip, then the inspector, waiting for each removal. */
  async function closeTooltipThenInspector(): Promise<void> {
    await closeTooltip();
    await browser.run('press', 'Escape');
    await browser.run('wait', '--fn', 'document.querySelector(".session-inspector") === null');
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

  /** Run one in-page probe setup, then hover the identified mark and wait for its tooltip. */
  async function openProbe(id: string, setup: string): Promise<void> {
    await browser.run('eval', setup);
    await browser.run('hover', `#${id}`);
    await browser.run('wait', '--fn', TOOLTIP_OPEN);
  }

  /** Assert the open tooltip overlaps and covers the layer, and returns its side. */
  async function expectTooltipCovers(probe: string, layer: string): Promise<string> {
    const result = await browser.json<OverlapResult>(overlapExpression(probe, layer));
    expect(result.hasProbe).toBe(true);
    expect(result.overlap).toBe(true);
    expect(result.topmost).toBe(true);
    expect(result.inside).toBe(true);
    return result.side;
  }

  return {
    tooltipBox,
    hoverOpen,
    closeTooltip,
    selectTask,
    closeTooltipThenInspector,
    expectContainedTooltip,
    reloadBoard,
    openProbe,
    expectTooltipCovers
  };
}
