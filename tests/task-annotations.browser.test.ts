/** @file Verify Radix context menu, Blocked halo styling, and persistence in real Chromium. */
import {afterAll, beforeAll, beforeEach, describe, expect, it} from 'bun:test';
import {Schema} from 'effect';
import type {Session, TaskAnnotation} from '../src/contracts';
import {createDemoSnapshot} from '../src/demo';
import {firstSession} from './board-fixtures';
import {createBrowserSession} from './browser-session';
import {builtAssetResponse, openEventStream} from './fixture-boundaries';
import {isBrowserEnabled} from './native-browser-environment';
import {mergeAnnotationFields} from './task-annotation-fields';
import {
  ADJACENT_CUES_PROBE,
  AdjacentCuesSchema,
  OVERVIEW_HALO_PROBE,
  OverviewGeometrySchema
} from './task-annotation-cue-probe';

const {browser, browserJson} = createBrowserSession(`ishiban-annotations-${process.pid}`);
const baseDemo = createDemoSnapshot();
const targetSession = {
  ...firstSession(baseDemo),
  sessionId: 'browser-task-1',
  title: 'Chromium task annotation fixture',
  source: 'persisted' as const,
  freshness: 'synced' as const,
  state: 'running' as const,
  latestTurn: null
};
const annotations = new Map<string, TaskAnnotation>();
let annotationRevision = 0;
let extraSessions: Session[] = [];
const sinks = new Set<ReadableStreamDefaultController<Uint8Array>>();
const encoder = new TextEncoder();
let server: ReturnType<typeof Bun.serve> | undefined;

const HaloProbeSchema = Schema.Struct({
  taskStatus: Schema.NullOr(Schema.String),
  hasNote: Schema.NullOr(Schema.String),
  boxShadow: Schema.String,
  haloBorderStyle: Schema.String,
  haloBorderColour: Schema.String,
  ariaLabel: Schema.String
});

const InspectorProbeSchema = Schema.Struct({
  statusValue: Schema.String,
  noteValue: Schema.String,
  hasBadge: Schema.Boolean
});

const UpdateStatusSchema = Schema.Literals(['blocked', 'prioritized']);
const UpdateRequestSchema = Schema.Struct({
  taskId: Schema.String,
  status: Schema.optional(Schema.NullOr(UpdateStatusSchema)),
  note: Schema.optional(Schema.String)
});
const UpdateRequestJSON = Schema.fromJsonString(UpdateRequestSchema);

/** Broadcast one annotation update over the fixture SSE stream without an event ID. */
function publishAnnotation(taskId: string, annotation: TaskAnnotation | null): void {
  const payload = JSON.stringify({
    workspaceId: 'browser-annotations',
    taskId,
    annotation,
    revision: annotationRevision
  });
  const frame = encoder.encode(`event: annotation\ndata: ${payload}\n\n`);
  for (const sink of sinks) sink.enqueue(frame);
}

/** Build the live snapshot including current persisted fixture annotations. */
function currentSnapshot() {
  return {
    ...baseDemo,
    workspaceId: 'browser-annotations',
    collector: {...baseDemo.collector, state: 'following' as const},
    taskAnnotations: Object.fromEntries(annotations),
    taskAnnotationRevision: annotationRevision,
    sessions: [targetSession, ...extraSessions]
  };
}

/** Persist one PUT /api/v1/task-annotations request in the fixture server. */
async function handleAnnotationPut(request: Request): Promise<Response> {
  const text = await request.text();
  const decoded = Schema.decodeUnknownSync(UpdateRequestJSON)(text);
  const saved = saveFixtureAnnotation(decoded);
  publishAnnotation(decoded.taskId, saved);
  return Response.json({
    workspaceId: 'browser-annotations',
    taskId: decoded.taskId,
    annotation: saved,
    revision: annotationRevision
  });
}

/** Apply a field-specific browser fixture edit to its saved annotation. */
function saveFixtureAnnotation(decoded: typeof UpdateRequestSchema.Type): TaskAnnotation | null {
  const {status, cleanNote} = mergeAnnotationFields(decoded, annotations.get(decoded.taskId));
  annotationRevision += 1;
  if (status === null && cleanNote.length === 0) {
    annotations.delete(decoded.taskId);
    return null;
  }
  const saved: TaskAnnotation = {
    status,
    note: cleanNote,
    updatedAt: '2026-12-09T20:40:00Z',
    revision: annotationRevision
  };
  annotations.set(decoded.taskId, saved);
  return saved;
}

/** Serve built Ishiban assets and stateful annotation API routes to Chromium. */
async function fixtureResponse(request: Request): Promise<Response> {
  const path = new URL(request.url).pathname;
  if (path === '/api/v1/snapshot') return Response.json(currentSnapshot());
  if (path === '/api/v1/events') return openEventStream(sinks);
  if (path === '/api/v1/task-annotations' && request.method === 'PUT') return handleAnnotationPut(request);
  if (path === '/api/v1/session-agent') {
    return Response.json({outcome: 'unavailable', agentType: null, configDisplayName: null});
  }
  if (path === '/api/v1/session-pull-requests') {
    return Response.json({outcome: 'ok', pullRequests: [], stack: {}});
  }
  return builtAssetResponse(path);
}

/** Start the fixture HTTP server and navigate Chromium to the live board. */
async function startFixture(): Promise<void> {
  server = Bun.serve({port: 0, idleTimeout: 0, fetch: fixtureResponse});
  await browser('open', `http://127.0.0.1:${server.port}/`);
  await browser('set', 'viewport', '1280', '720');
  await browser('wait', '--fn', 'document.querySelectorAll("button.session-mark").length === 1');
}

const HALO_PROBE = `(()=>{
  const mark=document.querySelector('button.session-mark[data-family-id="browser-task-1"]');
  if(!mark)throw new Error('Missing fixture mark');
  return {
    taskStatus:mark.getAttribute('data-task-status'),
    hasNote:mark.getAttribute('data-has-note'),
    boxShadow:getComputedStyle(mark).boxShadow,
    haloBorderStyle:getComputedStyle(mark,'::before').borderTopStyle,
    haloBorderColour:getComputedStyle(mark,'::before').borderTopColor,
    ariaLabel:mark.getAttribute('aria-label')??''
  };
})()`;

const INSPECTOR_PROBE = `(()=>{
  const status=document.querySelector('#inspector-task-status');
  const note=document.querySelector('#inspector-task-note');
  const badge=document.querySelector('.task-status-badge--blocked');
  if(!status||!note)throw new Error('Missing inspector annotation controls');
  return {statusValue:status.value,noteValue:note.value,hasBadge:Boolean(badge)};
})()`;

const MENU_FOCUSED_PROBE = `(()=>{
  const menu=document.querySelector('.task-context-menu');
  return menu instanceof HTMLElement && getComputedStyle(menu).visibility==='visible' && menu.contains(document.activeElement);
})()`;
const PRESENTATION_READY_PROBE = `(()=>{
  const button=[...document.querySelectorAll('.presentation-control button')]
    .find(item=>item.textContent?.trim()==='Panorama');
  return !document.querySelector('.task-context-menu') &&
    getComputedStyle(document.body).pointerEvents!=='none' &&
    button instanceof HTMLButtonElement && !button.closest('[aria-hidden=true]');
})()`;
const LAYOUT_HALO_PROBE = `(()=>{
  const mark=document.querySelector('button.session-mark[data-family-id="browser-task-1"],button.session-list-item[data-family-id="browser-task-1"]');
  if(!mark)throw new Error('Missing labelled task');
  const isList=mark.classList.contains('session-list-item');
  return {status:mark.getAttribute('data-task-status')??'',label:mark.getAttribute('aria-label')??'',
    glow:getComputedStyle(mark).boxShadow,
    ring:isList?getComputedStyle(mark).borderTopStyle:getComputedStyle(mark,'::before').borderTopStyle};
})()`;
const LayoutHaloSchema = Schema.Struct({
  status: Schema.String,
  label: Schema.String,
  glow: Schema.String,
  ring: Schema.String
});

/** Open the Radix context menu on the fixture task mark in Chromium. */
async function openTaskContextMenu(): Promise<void> {
  await browser(
    'eval',
    `(()=>{
      const mark=document.querySelector('button.session-mark[data-family-id="browser-task-1"]');
      const rect=mark.getBoundingClientRect();
      mark.dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true,button:2,clientX:rect.left+4,clientY:rect.top+4}));
      return true;
    })()`
  );
  await browser('wait', '--fn', 'Boolean(document.querySelector(".task-context-menu"))');
}

/** Exercise right-click Blocked halo, persistent note dialog, reload, and inspector edits. */
async function verifyBrowserTaskAnnotations(): Promise<void> {
  await openTaskContextMenu();
  await browser('find', 'role', 'menuitemradio', 'click', '--name', 'Blocked', '--exact');
  await browser(
    'wait',
    '--fn',
    'document.querySelector("button.session-mark[data-family-id=\'browser-task-1\']")?.getAttribute("data-task-status") === "blocked"'
  );

  const halo = await browserJson(HALO_PROBE, HaloProbeSchema);
  expect(halo.taskStatus).toBe('blocked');
  expect(halo.boxShadow).not.toBe('none');
  expect(halo.haloBorderStyle).toBe('dashed');
  expect(halo.ariaLabel).toContain('status: Blocked');

  await openTaskContextMenu();
  await browser('find', 'role', 'menuitem', 'click', '--name', 'Add note…', '--exact');
  await browser('wait', '--fn', 'Boolean(document.querySelector("#task-note-dialog-input"))');
  await browser('fill', '#task-note-dialog-input', 'Waiting on database migration');
  await browser('find', 'role', 'button', 'click', '--name', 'Save note', '--exact');
  await browser('wait', '--fn', '!document.querySelector("#task-note-dialog-input")');

  await browser('reload');
  await browser('wait', '--fn', 'document.querySelectorAll("button.session-mark").length === 1');
  const reloadedHalo = await browserJson(HALO_PROBE, HaloProbeSchema);
  expect(reloadedHalo.taskStatus).toBe('blocked');
  expect(reloadedHalo.hasNote).toBe('true');
  expect(reloadedHalo.boxShadow).not.toBe('none');
  expect(reloadedHalo.haloBorderStyle).toBe('dashed');

  await browser('eval', 'document.querySelector(\'button.session-mark[data-family-id="browser-task-1"]\').click()');
  await browser('wait', '--fn', 'Boolean(document.querySelector("#inspector-task-note"))');
  const inspected = await browserJson(INSPECTOR_PROBE, InspectorProbeSchema);
  expect(inspected).toEqual({
    statusValue: 'blocked',
    noteValue: 'Waiting on database migration',
    hasBadge: true
  });

  await browser('select', '#inspector-task-status', 'prioritized');
  await browser(
    'wait',
    '--fn',
    'document.querySelector("button.session-mark[data-family-id=\'browser-task-1\']")?.getAttribute("data-task-status") === "prioritized"'
  );
  const prioritizedHalo = await browserJson(HALO_PROBE, HaloProbeSchema);
  expect(prioritizedHalo.taskStatus).toBe('prioritized');
  expect(prioritizedHalo.boxShadow).not.toBe('none');
  expect(prioritizedHalo.haloBorderStyle).toBe('dashed');
  expect(prioritizedHalo.haloBorderColour).toBe('rgb(48, 76, 91)');
  expect(prioritizedHalo.ariaLabel).toContain('status: Prioritized');

  await browser('select', '#inspector-task-status', 'none');
  await browser(
    'wait',
    '--fn',
    'document.querySelector("button.session-mark[data-family-id=\'browser-task-1\']")?.getAttribute("data-task-status") === null'
  );
  await browser('fill', '#inspector-task-note', 'Migration landed');
  await browser('find', 'role', 'button', 'click', '--name', 'Save note', '--exact');
  await browser('wait', '--fn', 'document.querySelector(".task-annotation__status")?.textContent === "Note saved."');

  const clearedHalo = await browserJson(HALO_PROBE, HaloProbeSchema);
  expect(clearedHalo.taskStatus).toBeNull();
  expect(clearedHalo.hasNote).toBe('true');
  expect(annotations.get('browser-task-1')?.note).toBe('Migration landed');
}

/** Exercise one keyboard menu dismissal and every presentation halo. */
async function verifyKeyboardMenuAndHalo(): Promise<void> {
  annotations.set('browser-task-1', {status: 'blocked', note: 'Review', updatedAt: '2026-12-09T20:40:00Z'});
  await browser('reload');
  await browser('wait', '--fn', 'Boolean(document.querySelector("button.session-mark[data-task-status=blocked]"))');
  await browser('focus', 'button.session-mark[data-family-id="browser-task-1"]');
  await browser('press', 'Shift+F10');
  await browser('wait', '--fn', MENU_FOCUSED_PROBE);
  expect(await browserJson('document.querySelector(".task-tooltip")===null', Schema.Boolean)).toBe(true);
  await browser('press', 'Escape');
  await browser('wait', '--fn', PRESENTATION_READY_PROBE);

  for (const presentation of ['Panorama', 'Matrix', 'List']) {
    await browser('find', 'role', 'button', 'click', '--name', presentation, '--exact');
    for (const density of ['overview', 'compact', 'balanced', 'roomy', 'comfortable']) {
      await browser('select', 'select[aria-label="Mark density"]', density);
      const halo = await browserJson(LAYOUT_HALO_PROBE, LayoutHaloSchema);
      expect(halo.status).toBe('blocked');
      expect(halo.label).toContain('status: Blocked');
      expect(halo.glow).not.toBe('none');
      expect(halo.ring).toBe('dashed');
    }
  }
}

/** Verify a marked Overview task remains inside its cell beside a plain mark. */
async function verifyOverviewHalo(): Promise<void> {
  extraSessions = [{...targetSession, sessionId: 'browser-task-2', title: 'Adjacent task'}];
  annotations.set('browser-task-1', {status: 'blocked', note: '', updatedAt: '2026-12-09T20:40:00Z'});
  await browser('reload');
  await browser('wait', '--fn', 'document.querySelectorAll("button.session-mark").length === 2');
  const result = await browserJson(OVERVIEW_HALO_PROBE, OverviewGeometrySchema);
  expect(result.sameRow).toBe(true);
  expect(result.gap).toBeGreaterThanOrEqual(0);
  expect(result.haloRight).toBeLessThanOrEqual(result.neighbourLeft);
}

/** Check neighbouring status, waiting, focus and pulse cues at two densities. */
async function verifyAdjacentStatusCues(): Promise<void> {
  const second = {
    ...targetSession,
    sessionId: 'browser-task-2',
    title: 'Prioritized waiting',
    state: 'waiting' as const
  };
  extraSessions = [second, {...second, sessionId: 'browser-task-3', title: 'Waiting without status'}];
  annotations.set('browser-task-1', {status: 'blocked', note: '', updatedAt: '2026-12-09T20:40:00Z'});
  annotations.set('browser-task-2', {status: 'prioritized', note: '', updatedAt: '2026-12-09T20:40:00Z'});
  await browser('reload');
  await browser('wait', '--fn', 'document.querySelectorAll("button.session-mark").length === 3');
  await browser('eval', 'document.querySelector("button.session-mark[data-family-id=browser-task-1]").click()');
  for (const density of ['compact', 'roomy']) {
    await browser('select', 'select[aria-label="Mark density"]', density);
    await browser('focus', 'button.session-mark[data-family-id="browser-task-1"]');
    await browser('press', 'Tab');
    const cursor = baseDemo.cursor + (density === 'compact' ? 1 : 2);
    const frame = encoder.encode(
      `event: observation\nid: ${cursor}\ndata: ${JSON.stringify({
        cursor,
        workspaceId: 'browser-annotations',
        sessionId: second.sessionId,
        projection: {...second, title: `Prioritized waiting update ${cursor}`, lastEventId: cursor}
      })}\n\n`
    );
    for (const sink of sinks) sink.enqueue(frame);
    await browser(
      'wait',
      '--fn',
      'Boolean(document.querySelector("[data-session-id=browser-task-2] [data-session-update-pulse]"))'
    );
    const cues = await browserJson(ADJACENT_CUES_PROBE, AdjacentCuesSchema);
    expect(cues.sameRow).toBe(true);
    expect(cues.gap).toBeGreaterThan(0);
    expect(cues.dashed).toBe(true);
    expect(cues.glowContained).toBe(true);
    expect(cues.haloLeavesNeighbourClear).toBe(true);
    expect(cues.haloBordersSeparated).toBe(true);
    expect(cues.waiting).toBe(true);
    expect(cues.pulse).toBe(true);
    expect(cues.selected).toBe(true);
    expect(cues.focused).toBe(true);
    expect(cues.focusVisible).toBe(true);
    expect(cues.separated).toBe(true);
  }
}

describe.skipIf(!isBrowserEnabled)('real browser task annotations', () => {
  beforeAll(startFixture, 75_000);

  beforeEach(async () => {
    annotations.clear();
    annotationRevision = 0;
    extraSessions = [];
    await browser('reload');
    await browser('wait', '--fn', 'document.querySelectorAll("button.session-mark").length === 1');
  }, 50_000);

  afterAll(async () => {
    try {
      await browser('close');
    } finally {
      await server?.stop(true);
      sinks.clear();
    }
  }, 35_000);

  it(
    'applies a Blocked halo via Radix right-click menu, persists notes across reload, and edits in inspector',
    verifyBrowserTaskAnnotations,
    240_000
  );

  it(
    'opens the task menu by keyboard and retains an accessible halo across layouts',
    verifyKeyboardMenuAndHalo,
    120_000
  );

  it('keeps an overview halo within its marked cell beside an unlabelled task', verifyOverviewHalo, 60_000);

  it(
    'separates adjacent status rings while selection, focus, waiting and pulse are visible',
    verifyAdjacentStatusCues,
    60_000
  );
});
