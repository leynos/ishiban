/** @file Operate the static studio mockups by keyboard in Chromium (#163). */
import {afterAll, beforeAll, describe, expect, it} from 'bun:test';
import path from 'node:path';
import {Schema as S} from 'effect';
import {createBrowserSession, openBrowserAtBoardViewport} from './browser-session';
import {isBrowserEnabled} from './native-browser-environment';

const MOCKUPS = path.join(import.meta.dir, '..', 'reference', 'studio-mockups');
const {browser, browserJson} = createBrowserSession(`ishiban-studio-mockups-${process.pid}`);
let server: ReturnType<typeof Bun.serve> | undefined;

/** Serve one mockup file; for example, /ishiban-studio.css. */
async function mockupResponse(request: Request): Promise<Response> {
  const file = Bun.file(path.join(MOCKUPS, new URL(request.url).pathname.replaceAll('/', '')));
  // Chromium also asks for an icon, which the mockups do not have.
  return (await file.exists()) ? new Response(file) : new Response(null, {status: 404});
}

/** Load a fresh page whose clipboard accepts or refuses every copy. */
async function open(page: string, isClipboardWorking = true): Promise<void> {
  await browser('open', `${server?.url}${page}`);
  await browser(
    'eval',
    `window.copied=[];Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:(text)=>
      ${isClipboardWorking} ? (window.copied.push(text), Promise.resolve()) : Promise.reject(new Error('denied'))}})`
  );
}

/** Focus one control and press a key on it. */
async function press(selector: string, key = 'Enter'): Promise<void> {
  await browser('focus', selector);
  await browser('press', key);
}

/** Evaluate one expression that yields text. */
const text = (expression: string) => browserJson(`String(${expression})`, S.String);
/** Report whether the control with the focus matches a selector. */
const isFocused = (selector: string) =>
  browserJson(`document.activeElement.matches(${JSON.stringify(selector)})`, S.Boolean);

/** Let a real shell split a generated Lody command; for example, a quoted word is one line. */
function shellWords(command: string): string[] {
  const shell = Bun.spawnSync(['bash', '-c', command.replace(/^lody /, `printf '%s\\n' `)]);
  return shell.stdout.toString().trimEnd().split('\n');
}

/** Expect an honest failure, and a dialog that returns the focus. */
async function verifyRefusedCopy(button: string, part: string): Promise<void> {
  await press(button);
  await browser('wait', 'dialog[open]');
  expect(await text('document.getElementById("toast").textContent')).toContain('Copy failed');
  expect(await text('document.querySelector("dialog textarea").value')).toContain(part);
  expect(await text('getSelection().toString().length > 0 || document.activeElement.selectionEnd > 0')).toBe('true');
  await browser('press', 'Escape');
  expect(await isFocused(button)).toBe(true);
}

/** Select roadmap anchors, and toggle a task, without a pointer. */
async function verifyRoadmap(): Promise<void> {
  await open('gist-roadmap-viewer.html');
  const inspected = 'document.getElementById("inspector-anchor-code").textContent';
  const step = await text('document.querySelector(".step-head button").dataset.selectAnchor');
  await press('.step-head button');
  expect(await text(inspected)).toBe(`STEP ${step}`);
  expect(await isFocused(`.step-head button[data-select-anchor="${step}"]`)).toBe(true);
  const isDone = 'document.querySelector(".task-check").checked';
  const before = await text(isDone);
  await press('.task-check', 'Space');
  expect(await text(isDone)).not.toBe(before);
  expect(await isFocused('.task-check')).toBe(true);
  await press('#toggle-insp-btn');
  expect(await isFocused('#toggle-insp-btn')).toBe(true);
  await press('[data-view="dag"]');
  const task = await text('document.querySelector(".dag-node:last-of-type").dataset.selectAnchor');
  await press(`.dag-node[data-select-anchor="${task}"]`);
  expect(await text(inspected)).toBe(`TASK ${task}`);
  expect(await isFocused(`.dag-node[data-select-anchor="${task}"]`)).toBe(true);
}

/** Choose issues by keyboard, and keep the operator's own prompt. */
async function verifyIssuePrompt(): Promise<void> {
  await open('issue-to-prompt.html');
  await press('#issue-list .issue-item:nth-child(2) input', 'Space');
  expect(await isFocused('#issue-list .issue-item:nth-child(2) input')).toBe(true);
  await press('#issue-list .issue-item:nth-child(3) button');
  expect(await isFocused('#issue-list .issue-item:nth-child(3) button[aria-pressed="true"]')).toBe(true);
  await browser('fill', '#prompt-editor', 'My own words');
  await press('#issue-list .issue-item:nth-child(4) button');
  await press('[data-recipe="tdd"]');
  await press('[data-ctx="comments"]');
  const prompt = 'document.getElementById("prompt-editor").value';
  expect(await text(prompt)).toBe('My own words');
  await press('#reset-prompt');
  expect(await text(prompt)).toContain('## Objective');
  await press('#copy-prompt');
  expect(await text('window.copied[0] === document.getElementById("prompt-editor").value')).toBe('true');
  expect(await text('document.getElementById("toast").textContent')).toContain('copied');
  const branch = "fix it's $(echo run)";
  await browser('fill', '#branch-input', branch);
  await press('#copy-cli');
  const words = shellWords(await text('window.copied[1]'));
  expect(words[words.indexOf('--branch') + 1]).toBe(branch);
  expect(words.at(-1)).toBe('--json');
}

/** Quote a prompt for a real shell, and never hide a running turn. */
async function verifySessionViewer(): Promise<void> {
  await open('lody-session-viewer.html');
  const hostile = `it's $(echo run) \`echo run\` "quoted" \\ $HOME`;
  await browser('fill', '#composer-input', hostile);
  await press('#copy-chat-cli');
  expect(shellWords(await text('window.copied[0]')).at(-1)).toBe(hostile);
  const running = await text('SESSIONS.find((session) => session.activity === "running").id');
  const control = `[data-select-session="${running}"]`;
  await press(control);
  expect(await isFocused(control)).toBe(true);
  const activity = 'currentSession().activity + currentTab().turns.length';
  const before = await text(activity);
  await browser('fill', '#composer-input', 'Next step');
  await press('#composer-input', 'Control+Enter');
  expect(await text(activity)).toBe(before);
  expect(await text('document.getElementById("composer-input").value')).toBe('Next step');
  const tabbed = await text('SESSIONS.find((session) => session.tabs.length > 1).id');
  await press(`[data-select-session="${tabbed}"]`);
  await press('[data-select-tab="1"]');
  expect(await isFocused('[data-select-tab="1"][aria-selected="true"]')).toBe(true);
}

/** Report a refused copy on every page. */
async function verifyRefusedCopies(): Promise<void> {
  await open('issue-to-prompt.html', false);
  await verifyRefusedCopy('#copy-prompt', '## Objective');
  await open('lody-session-viewer.html', false);
  await verifyRefusedCopy('#copy-chat-cli', 'lody session chat');
  await open('gist-roadmap-viewer.html', false);
  await verifyRefusedCopy('#copy-cli-btn', 'mapsplice complete');
}

/** Keep a hovered active button readable. */
async function verifyActiveHover(): Promise<void> {
  await open('gist-roadmap-viewer.html');
  await browser('hover', '[data-view].btn--active');
  const colours = 'getComputedStyle(document.querySelector("[data-view].btn--active"))';
  await browser('wait', '--fn', `${colours}.backgroundColor === 'rgb(31, 83, 70)'`);
  expect(await text(`${colours}.color !== ${colours}.backgroundColor`)).toBe('true');
}

describe.skipIf(!isBrowserEnabled)('studio mockups in Chromium', () => {
  beforeAll(async () => {
    server = Bun.serve({hostname: '127.0.0.1', port: 0, fetch: mockupResponse});
    await openBrowserAtBoardViewport(browser, `${server.url}index.html`);
  }, 75_000);

  afterAll(async () => {
    try {
      await browser('close');
    } finally {
      await server?.stop(true);
    }
  }, 35_000);

  it('selects roadmap anchors and keeps the focus', verifyRoadmap, 120_000);
  it('selects issues and keeps edits', verifyIssuePrompt, 120_000);
  it('quotes prompts and keeps a running turn', verifySessionViewer, 120_000);
  it('says when a copy fails', verifyRefusedCopies, 120_000);
  it('keeps a hovered active button readable', verifyActiveHover, 120_000);
});
