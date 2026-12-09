/** @file Share tooltip measurement and probe helpers across the Chromium suites. */
import {expect} from 'bun:test';
import {Schema} from 'effect';
import type {BrowserSession} from './browser-session';

/** The first real task mark rendered by the demo board. */
export const MARK = 'button.session-mark:not(.session-mark--empty)';
/** Wait until Radix has mounted the portalled content. */
export const TOOLTIP_OPEN = 'document.querySelector(".task-tooltip") !== null';
/** Wait until no tooltip content is mounted. */
export const TOOLTIP_CLOSED = 'document.querySelector(".task-tooltip") === null';

const TooltipBoxSchema = Schema.Struct({
  left: Schema.Number,
  top: Schema.Number,
  right: Schema.Number,
  bottom: Schema.Number,
  width: Schema.Number,
  zIndex: Schema.Number,
  inScroll: Schema.Boolean,
  parentIsBody: Schema.Boolean
});
const OverlapSchema = Schema.Struct({
  side: Schema.String,
  overlap: Schema.Boolean,
  topmost: Schema.Boolean,
  inside: Schema.Boolean,
  hasProbe: Schema.Boolean
});
const HorizontalSchema = Schema.Struct({left: Schema.Number, right: Schema.Number});
const ZIndexSchema = Schema.Struct({tooltip: Schema.Number, inspector: Schema.Number});
/** The horizontal insets, placement side and inspector state for the open tooltip. */
export const EdgeStateSchema = Schema.Struct({
  left: Schema.Number,
  right: Schema.Number,
  side: Schema.String,
  inspectorOpen: Schema.Boolean
});
/** Computed colour tokens, wrapping bounds and the active density and presentation. */
export const StylesSchema = Schema.Struct({
  background: Schema.String,
  text: Schema.String,
  mutedText: Schema.String,
  width: Schema.Number,
  maxWidth: Schema.Number,
  density: Schema.String,
  presentation: Schema.String
});

/** Parse a computed rgb() colour into its red, green and blue channels. */
function rgbChannels(colour: string): readonly [number, number, number] {
  const [red, green, blue] = colour.match(/\d+/gu)?.map(Number) ?? [];
  if (red === undefined) throw new Error(`Unsupported computed colour: ${colour}`);
  if (green === undefined) throw new Error(`Unsupported computed colour: ${colour}`);
  if (blue === undefined) throw new Error(`Unsupported computed colour: ${colour}`);
  return [red, green, blue];
}

/** Convert one 0-255 colour channel to its WCAG linear-light fraction. */
function linearizeChannel(channel: number): number {
  const fraction = channel / 255;
  return fraction <= 0.03928 ? fraction / 12.92 : ((fraction + 0.055) / 1.055) ** 2.4;
}

/**
 * Compute the WCAG contrast ratio between two computed rgb() colours.
 * @param foreground Foreground colour as returned by getComputedStyle.
 * @param background Background colour as returned by getComputedStyle.
 * @returns The ratio from 1 for identical colours to 21 for black on white.
 * @example
 * contrastRatio('rgb(23, 32, 28)', 'rgb(250, 249, 244)') >= 4.5; // true
 */
export function contrastRatio(foreground: string, background: string): number {
  const [foregroundRed, foregroundGreen, foregroundBlue] = rgbChannels(foreground);
  const [backgroundRed, backgroundGreen, backgroundBlue] = rgbChannels(background);
  const foregroundLuminance =
    0.2126 * linearizeChannel(foregroundRed) +
    0.7152 * linearizeChannel(foregroundGreen) +
    0.0722 * linearizeChannel(foregroundBlue);
  const backgroundLuminance =
    0.2126 * linearizeChannel(backgroundRed) +
    0.7152 * linearizeChannel(backgroundGreen) +
    0.0722 * linearizeChannel(backgroundBlue);
  const lighter = Math.max(foregroundLuminance, backgroundLuminance);
  const darker = Math.min(foregroundLuminance, backgroundLuminance);
  return (lighter + 0.05) / (darker + 0.05);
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
    return {side:tip.getAttribute('data-side')??'',overlap,
      topmost:overlap?tip.contains(at)||at===tip:false,
      inside:box.left>=0&&box.top>=0&&box.right<=innerWidth&&box.bottom<=innerHeight,
      hasProbe:Boolean(probeNode)};})()`;
}

/**
 * Bind the shared tooltip measurements to one suite's browser session.
 * @param session Browser session already bound to the suite's session name.
 * @returns Helpers that keep the metric logic out of every case body.
 * @example
 * const {hoverOpen, expectContainedTooltip} = tooltipBrowserHelpers(session);
 */
/** Return the open tooltip's box, stacking level and portal ancestry. */
async function tooltipBox(session: BrowserSession) {
  return session.browserJson(
    `(()=>{const tip=document.querySelector('.task-tooltip');const box=tip.getBoundingClientRect();
      return {left:box.left,top:box.top,right:box.right,bottom:box.bottom,width:box.width,
        zIndex:Number.parseInt(getComputedStyle(tip).zIndex,10),
        inScroll:Boolean(tip.closest('.board-scroll')),
        parentIsBody:tip.parentElement?.parentElement === document.body};})()`,
    TooltipBoxSchema
  );
}

/** Hover the first mark and wait for its delayed tooltip. */
async function hoverOpen(session: BrowserSession): Promise<void> {
  await session.browser('hover', MARK);
  await session.browser('wait', '--fn', TOOLTIP_OPEN);
}

/** Close the open tooltip and wait for its content to unmount. */
async function closeTooltip(session: BrowserSession): Promise<void> {
  await session.browser('press', 'Escape');
  await session.browser('wait', '--fn', TOOLTIP_CLOSED);
}

/** Select the demo planning task and wait for its docked inspector. */
async function selectTask(session: BrowserSession): Promise<void> {
  await session.browser('find', 'role', 'button', 'click', '--name', 'Synthetic planning task 01');
  await session.browser('wait', '--fn', 'document.querySelector(".session-inspector") !== null');
}

/** Close the open tooltip, then the inspector, waiting for each removal. */
async function closeTooltipThenInspector(session: BrowserSession): Promise<void> {
  await closeTooltip(session);
  await session.browser('press', 'Escape');
  await session.browser('wait', '--fn', 'document.querySelector(".session-inspector") === null');
}

/** Assert the open tooltip is inside the given viewport and above the board layers. */
async function expectContainedTooltip(session: BrowserSession, width = 1280, height = 1200): Promise<void> {
  const box = await tooltipBox(session);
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
async function reloadBoard(session: BrowserSession, width: number, height: number): Promise<void> {
  await session.browser('set', 'viewport', String(width), String(height));
  await session.browser('reload');
  await session.browser('wait', '--fn', 'document.querySelectorAll(".session-mark").length > 10');
}

/** Run one in-page probe setup, then hover the identified mark and wait for its tooltip. */
async function openProbe(session: BrowserSession, id: string, setup: string): Promise<void> {
  await session.browser('eval', setup);
  await session.browser('hover', `#${id}`);
  await session.browser('wait', '--fn', TOOLTIP_OPEN);
}

/** Assert the open tooltip overlaps and covers the layer, and returns its side. */
async function expectTooltipCovers(session: BrowserSession, probe: string, layer: string): Promise<string> {
  const result = await session.browserJson(overlapExpression(probe, layer), OverlapSchema);
  expect(result.hasProbe).toBe(true);
  expect(result.overlap).toBe(true);
  expect(result.topmost).toBe(true);
  expect(result.inside).toBe(true);
  return result.side;
}

/** Assert the open tooltip keeps the eight-pixel horizontal viewport inset. */
async function expectHorizontalInset(session: BrowserSession, width = 1280): Promise<void> {
  const box = await session.browserJson(
    `(()=>{const tip=document.querySelector('.task-tooltip');const box=tip.getBoundingClientRect();
      return {left:box.left,right:box.right};})()`,
    HorizontalSchema
  );
  expect(box.left).toBeGreaterThanOrEqual(8 - 0.5);
  expect(box.right).toBeLessThanOrEqual(width - 8 + 0.5);
}

/** Read the horizontal insets, side and inspector state for the open tooltip. */
async function edgeState(session: BrowserSession) {
  return session.browserJson(
    `(()=>{const tip=document.querySelector('.task-tooltip');const box=tip.getBoundingClientRect();
      return {left:box.left,right:box.right,side:tip.getAttribute('data-side')??'',
        inspectorOpen:document.querySelector('.session-inspector')!==null};})()`,
    EdgeStateSchema
  );
}

/** Read the tooltip's stacking level and the inspector's for comparison. */
async function zIndexes(session: BrowserSession) {
  return session.browserJson(
    `(()=>{const parse=(node)=>{const value=Number.parseInt(getComputedStyle(node).zIndex,10);
      return Number.isNaN(value)?0:value;};
      return {tooltip:parse(document.querySelector('.task-tooltip')),
        inspector:parse(document.querySelector('.session-inspector'))};})()`,
    ZIndexSchema
  );
}

/**
 * Bind the shared tooltip measurements to one suite's browser session.
 * @param session Browser session already bound to the suite's session name.
 * @returns Helpers that keep the metric logic out of every case body.
 * @example
 * const {hoverOpen, expectContainedTooltip} = tooltipBrowserHelpers(session);
 */
export function tooltipBrowserHelpers(session: BrowserSession) {
  return {
    tooltipBox: () => tooltipBox(session),
    hoverOpen: () => hoverOpen(session),
    closeTooltip: () => closeTooltip(session),
    selectTask: () => selectTask(session),
    closeTooltipThenInspector: () => closeTooltipThenInspector(session),
    expectContainedTooltip: (width?: number, height?: number) => expectContainedTooltip(session, width, height),
    reloadBoard: (width: number, height: number) => reloadBoard(session, width, height),
    openProbe: (id: string, setup: string) => openProbe(session, id, setup),
    expectTooltipCovers: (probe: string, layer: string) => expectTooltipCovers(session, probe, layer),
    expectHorizontalInset: (width?: number) => expectHorizontalInset(session, width),
    edgeState: () => edgeState(session),
    zIndexes: () => zIndexes(session)
  };
}
