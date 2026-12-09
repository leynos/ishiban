/** @file Measure task pulses and prove node identity across tooltip states. */
import {expect} from 'bun:test';
import {Schema} from 'effect';
import type {Snapshot} from '../src/contracts';
import type {BrowserSession} from './browser-session';
import type {TooltipBoardServer} from './tooltip-board-server';
import {MARK, TOOLTIP_CLOSED, TOOLTIP_OPEN} from './tooltip-browser-helpers';

const PulseSchema = Schema.Struct({
  pulseWidth: Schema.Number,
  pulseHeight: Schema.Number,
  pulseLeft: Schema.Number,
  pulseTop: Schema.Number,
  taskWidth: Schema.Number,
  taskHeight: Schema.Number,
  taskLeft: Schema.Number,
  taskTop: Schema.Number,
  tooltipOpen: Schema.Boolean
});
const IdentitySchema = Schema.Struct({
  pulseConnected: Schema.Boolean,
  markConnected: Schema.Boolean,
  samePulse: Schema.Boolean,
  sameMark: Schema.Boolean
});

/** Browser session, snapshot and fixture access shared by the pulse cases. */
export interface PulseBrowserContext {
  readonly session: BrowserSession;
  readonly snapshot: Snapshot;
  readonly readServer: () => TooltipBoardServer | undefined;
  readonly hoverOpen: () => Promise<void>;
}

/** Wait for the fixture stream, publish one observation and let the board apply it. */
async function publishObservation(context: PulseBrowserContext, cursor: number): Promise<void> {
  const server = context.readServer();
  if (server === undefined) throw new Error('The tooltip fixture must start before measurement.');
  const deadline = Date.now() + 5000;
  while (server.sinkCount() === 0 && Date.now() < deadline) await Bun.sleep(20);
  if (server.sinkCount() === 0) throw new Error('The tooltip fixture never accepted an event stream.');
  server.publishObservation(cursor);
}

/** Build the page expression that runs handler lines when the cursor's pulse appears. */
function pulseObserver(cursor: number, setup: string, handler: string): string {
  return `(()=>{${setup}window.tipObserver?.disconnect();
    window.tipObserver=new MutationObserver(()=>{
      const pulse=document.querySelector('[data-session-update-pulse="${cursor}"]');if(!pulse)return;
      ${handler}
    });
    window.tipObserver.observe(document.querySelector('.board-scroll'),{subtree:true,childList:true});
    return true;})()`;
}

/** One pulse observation with the page setup, capture handler and readiness check. */
interface PulseObservation {
  readonly cursor: number;
  readonly setup: string;
  readonly handler: string;
  readonly readyExpression: string;
}

/** Install one pulse observer, publish the observation and wait for its capture. */
async function observePulse(context: PulseBrowserContext, observation: PulseObservation): Promise<void> {
  const {cursor, setup, handler, readyExpression} = observation;
  await context.session.browser('eval', pulseObserver(cursor, setup, handler));
  await publishObservation(context, cursor);
  await context.session.browser('wait', '--fn', readyExpression);
}

/** Publish one observation and resolve its pulse against the owning task button. */
async function measurePulse(context: PulseBrowserContext, cursor: number) {
  await observePulse(context, {
    cursor,
    setup: 'window.tipPulse=null;',
    handler: `const task=pulse.parentElement;
      // Layout boxes ignore both the hover transform and the pulse animation's scale.
      window.tipPulse={pulseWidth:pulse.offsetWidth,pulseHeight:pulse.offsetHeight,
        // These are relative to the task, which is the pulse's offset parent.
        pulseLeft:pulse.offsetLeft,pulseTop:pulse.offsetTop,
        taskWidth:task.offsetWidth,taskHeight:task.offsetHeight,
        taskLeft:task.offsetLeft,taskTop:task.offsetTop,
        tooltipOpen:document.querySelector('.task-tooltip')!==null};`,
    readyExpression: 'window.tipPulse !== null'
  });
  return context.session.browserJson('window.tipPulse', PulseSchema);
}

/** Show that opening a tooltip changes neither the task geometry nor its pulse bounds. */
async function verifyPulseWithTooltip(context: PulseBrowserContext): Promise<void> {
  const withoutTooltip = await measurePulse(context, context.snapshot.cursor + 1);
  expect(withoutTooltip.tooltipOpen).toBe(false);

  await context.session.browser('hover', '.board-heading h1');
  await context.hoverOpen();
  const withTooltip = await measurePulse(context, context.snapshot.cursor + 2);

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
  expect(await context.session.browser('eval', TOOLTIP_OPEN)).toBe('true');
}

/** Arm one observation's pulse and a one-shot capture at the real pointer or focus event. */
async function armPulseIdentity(context: PulseBrowserContext, cursor: number): Promise<void> {
  await observePulse(context, {
    cursor,
    setup: `window.tipIdentity=null;window.tipAtEvent=null;
      window.__realDateNow=window.__realDateNow??Date.now;
      // Freeze the page clock so heavy CLI latency cannot outlive the 900 ms cue.
      const frozen=Date.now();window.__frozenNow=frozen;Date.now=()=>frozen;`,
    handler: `window.tipObserver?.disconnect();
      const mark=pulse.parentElement;window.tipIdentity={pulse,mark};
      const capture=()=>{window.tipAtEvent={pulseConnected:pulse.isConnected,markConnected:mark.isConnected,
        samePulse:document.querySelector('[data-session-update-pulse="'+pulse.dataset.sessionUpdatePulse+'"]')===pulse,
        sameMark:document.querySelector('button[data-family-id="'+mark.dataset.familyId+'"]')===mark};};
      mark.addEventListener('pointerenter',capture,{once:true});
      mark.addEventListener('focus',capture,{once:true});`,
    readyExpression: 'window.tipIdentity !== null'
  });
}

/** Restore the real page clock after one identity capture. */
async function restorePulseClock(context: PulseBrowserContext): Promise<void> {
  await context.session.browser(
    'eval',
    '(()=>{if(window.__realDateNow){Date.now=window.__realDateNow;}return true;})()'
  );
}

/** Assert the recorded identity kept both nodes connected and unchanged. */
function expectIdentityHeld(identity: typeof IdentitySchema.Type): void {
  expect(identity.pulseConnected).toBe(true);
  expect(identity.markConnected).toBe(true);
  expect(identity.samePulse).toBe(true);
  expect(identity.sameMark).toBe(true);
}

/** Read the identity captured when the real pointer or focus event reached the mark. */
async function expectEventIdentity(context: PulseBrowserContext): Promise<void> {
  await context.session.browser('wait', '--fn', 'window.tipAtEvent !== null');
  expectIdentityHeld(await context.session.browserJson('window.tipAtEvent', IdentitySchema));
}

/** Compare the rendered mark and pulse with the nodes stashed before the event. */
async function expectStoredIdentity(context: PulseBrowserContext): Promise<void> {
  expectIdentityHeld(
    await context.session.browserJson(
      `(()=>{const {pulse,mark}=window.tipIdentity;
        return {pulseConnected:pulse.isConnected,markConnected:mark.isConnected,
          samePulse:document.querySelector('[data-session-update-pulse="'+pulse.dataset.sessionUpdatePulse+'"]')===pulse,
          sameMark:document.querySelector('button[data-family-id="'+mark.dataset.familyId+'"]')===mark};})()`,
      IdentitySchema
    )
  );
}

/** Run one activation phase and prove the stashed nodes survive the tooltip transition. */
async function verifyIdentityPhase(
  context: PulseBrowserContext,
  cursor: number,
  activation: readonly [string, string]
): Promise<void> {
  const [command, argument] = activation;
  await armPulseIdentity(context, cursor);
  await context.session.browser(command, argument);
  await expectEventIdentity(context);
  await context.session.browser('wait', '--fn', TOOLTIP_OPEN);
  await expectStoredIdentity(context);
  await restorePulseClock(context);
}

/** Prove hover and focus keep the same mark and pulse nodes while the tooltip opens. */
async function verifyPulseIdentity(context: PulseBrowserContext): Promise<void> {
  await verifyIdentityPhase(context, context.snapshot.cursor + 1, ['hover', MARK]);

  await context.session.browser('press', 'Escape');
  await context.session.browser('wait', '--fn', TOOLTIP_CLOSED);

  await verifyIdentityPhase(context, context.snapshot.cursor + 2, ['focus', MARK]);
}

/**
 * Bind the pulse geometry and identity cases to one suite's browser session.
 * @param context Browser session, snapshot and fixture access shared by the cases.
 * @returns The pulse cases, keeping measurement details out of the suite body.
 */
export function pulseBrowserHelpers(context: PulseBrowserContext) {
  return {
    verifyPulseWithTooltip: () => verifyPulseWithTooltip(context),
    verifyPulseIdentity: () => verifyPulseIdentity(context)
  };
}
