/** @file Assert rendered PR target cut-outs, review glyphs and activity key styles in Chromium. */
import {expect} from 'bun:test';
import {Schema} from 'effect';
import {
  AWAITING_BACKGROUND_PROBE,
  BackgroundStyleSchema,
  CODERABBIT_RABBIT_PROBE,
  CodeRabbitStyleSchema,
  cutoutProbeExpression,
  CutoutStyleSchema
} from './board-layout-probes';
import type {BrowserSession} from './browser-session';

/**
 * Verify top-right PR target cut-outs and awaiting-background styling.
 * @param session Owned browser commands and schema-decoded evaluation.
 * @returns Completion after all density and list visual cues are checked.
 * @throws When the browser command fails or a required visual cue is absent.
 * @example
 * await verifyMarkVisualCues(createBrowserSession('layout-visual-cues'));
 */
export async function verifyMarkVisualCues(session: BrowserSession): Promise<void> {
  const {browser, browserJson} = session;
  /** Read the cut-out pseudo-element and activity key geometry for one control. */
  async function readCutout(selector: string) {
    return browserJson(cutoutProbeExpression(selector), CutoutStyleSchema);
  }

  const markSelector = 'button.session-mark[data-non-default-pr-target="true"]';
  const overview = await readCutout(markSelector);
  expect(overview.content).toBe('none');
  expect(overview.keyCount).toBe(6);
  expect(overview.keySize).toBe(12);
  expect(overview.keyGlyphVisible).toBe(true);
  const overviewAutomation = await browserJson(
    `(() => {
      const glyph = document.querySelector('button.activity-awaiting-background[data-idle-automation="true"] > .session-mark__glyph');
      return glyph?.textContent === 'A' && glyph.getBoundingClientRect().width > 0;
    })()`,
    Schema.Boolean
  );
  expect(overviewAutomation).toBe(true);
  const overviewRabbit = await browserJson(CODERABBIT_RABBIT_PROBE, CodeRabbitStyleSchema);
  expect(overviewRabbit.rabbitDisplay).toBe('none');
  expect(overviewRabbit.glyphDisplay).not.toBe('none');
  expect(overviewRabbit.glyphText).toBe('·');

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
    const rabbit = await browserJson(CODERABBIT_RABBIT_PROBE, CodeRabbitStyleSchema);
    expect(rabbit.glyphDisplay).toBe('none');
    expect(rabbit.rabbitDisplay).toBe('block');
    expect(rabbit.rabbitWidth).toBeGreaterThan(0);
    expect(Math.abs(rabbit.rabbitWidth - rabbit.markFontSize * 1.1)).toBeLessThan(0.75);
    expect(rabbit.rabbitLoaded).toBe(true);
  }

  const styles = await browserJson(AWAITING_BACKGROUND_PROBE, BackgroundStyleSchema);
  expect(styles).toEqual({
    runningBackground: 'rgb(23, 63, 53)',
    runningImage: 'none',
    idleStriped: true,
    sameBorder: true,
    color: 'rgb(241, 238, 229)',
    runningGlyph: '↗',
    awaitingGlyph: 'A'
  });

  await browser('find', 'role', 'button', 'click', '--name', 'List', '--exact');
  await verifyListStripe(session);
  const listItem = await readCutout('button.session-list-item[data-non-default-pr-target="true"]');
  expect(listItem.content).not.toBe('none');
  expect(listItem.width).toBeGreaterThan(0);
  expect(listItem.height).toBeGreaterThan(0);
  expect(listItem.position).toBe('absolute');
  expect(listItem.top).toBe(0);
  expect(listItem.right).toBe(0);
  expect(listItem.backgroundImage).toContain(listItem.edgeRgb);
}

/** Verify the stripe reaches the List row after switching presentation. */
async function verifyListStripe({browserJson}: BrowserSession): Promise<void> {
  const listStripe = await browserJson(
    `(() => {
      const row = document.querySelector('button.session-list-item[data-idle-automation="true"]');
      return !!row && getComputedStyle(row).backgroundImage.includes('repeating-linear-gradient');
    })()`,
    Schema.Boolean
  );
  expect(listStripe).toBe(true);
}
