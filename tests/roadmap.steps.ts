/** @file Exercise the live Studio boundary with a deterministic HTTP fixture. */
import {afterAll, expect, spyOn} from 'bun:test';
import {withState} from './cucumber.js';
import {cleanup, render, screen, fireEvent, waitFor, within} from '@testing-library/react/pure';
import {createElement} from 'react';
import {roadmapWithTasks} from './gist-roadmap-fixtures';
import {createDemoSnapshot} from '../src/demo';
import {StudioPage} from './studio-page';

const originalPage = globalThis.location.href;
const original = globalThis.fetch;
const {Given, When, Then} = withState<{reads: string[]}>();
afterAll(() => {
  globalThis.localStorage.clear();
  globalThis.history.replaceState(null, '', originalPage);
  cleanup();
  globalThis.fetch = original;
});

Given('the workspace links three repositories with cached progress for the second', () => {
  const reads: string[] = [];
  const metadata = {workspaceId: 'ws', freshness: 'cached', syncedAt: null, errorCategory: null};
  const fetchPage = async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'http://localhost');
    if (url.pathname === '/api/v1/studio/repositories') {
      return Response.json({
        ...metadata,
        repositories: ['team/a', 'team/b', 'team/c'].map((repository) => ({
          repository,
          accessStatus: 'accessible',
          isPrivate: false,
          openIssueCount: 0,
          graphqlRemaining: null,
          roadmapProgress: repository === 'team/b' ? '3/7 · 43%' : null
        }))
      });
    }
    if (url.pathname !== '/api/v1/studio/roadmap') return new Response(null, {status: 503});
    const repository = url.searchParams.get('repo') ?? '';
    reads.push(repository);
    return Response.json({...metadata, repository, path: 'roadmap.md', oid: 'abc', markdown: 'No numbered tasks.'});
  };
  globalThis.fetch = Object.assign(fetchPage, {preconnect: () => null});
  return {reads};
});
When('the operator opens the roadmap page', async (state) => {
  render(createElement(StudioPage, {isDemo: false, workspaceSlug: 'ws', roadmap: true}));
  await screen.findByText('No numbered tasks.');
  return state;
});
Then('only the selected roadmap is requested', (state) => {
  expect(state.reads).toEqual(['team/b']);
  expect(document.querySelector('.studio-shell > .studio-rail #gist-repository')).toBeTruthy();
  expect(document.querySelector('.studio-shell > .studio-main')).toBeTruthy();
  expect(document.querySelector('.studio-shell > .studio-inspector')).toBeTruthy();
  return state;
});
Then('the picker shows cached progress without scanning the other projects', (state) => {
  expect(screen.getByRole('option', {name: 'team/b · 3/7 · 43%'})).toBeTruthy();
  expect(screen.getByRole('option', {name: 'team/c · Open roadmap'})).toBeTruthy();
  expect(screen.queryByText(/Checking \d+ of/)).toBeNull();
  return state;
});

const lines = [
  '## 2. Delivery',
  'Phase introduction',
  '### 2.0. Shipping',
  'Step introduction',
  '- [ ] 2.0.1. First task',
  '- [ ] 2.0.2. Ship changes',
  '  - Success: changes ship.'
];
const revision = 'a'.repeat(40);
const rows = [
  ['plain', 'Markdown only', []],
  ['done', '4/4 · 100%', []],
  ['busy', '0/2 · 0%', ['2.0.1', '2.0.2']],
  ['blocked', '1/2 · 50%', []],
  ['next', '1/2 · 50%', ['2.0.2']],
  ['missing', 'Unavailable', []]
] as const;

/** A downstream chain and a second path that also needs the other upstream task. */
const consumerGraph = {
  groups: {},
  tasks: [
    {number: '1.1.1', state: 'open', requires: [], external_requires: [{project: 'busy', start: '2.0.2', end: null}]},
    {number: '1.1.2', state: 'open', requires: ['1.1.1'], external_requires: []},
    {number: '1.1.3', state: 'open', requires: [], external_requires: [{project: 'busy', start: '2.0', end: null}]}
  ]
};

/** Simulate two actionable tasks and a single matching Lody observation. */
function appResponse(url: URL, reads: string[]) {
  const metadata = {workspaceId: 'ws', freshness: 'cached', syncedAt: null, errorCategory: null};
  if (url.pathname.endsWith('/repositories'))
    return Response.json({
      ...metadata,
      repositories: rows.map(([name, roadmapProgress, roadmapReady]) => ({
        repository: `org/${name}`,
        roadmapProgress,
        roadmapReady,
        roadmapGraph: name === 'next' ? consumerGraph : undefined,
        accessStatus: 'accessible',
        isPrivate: false,
        openIssueCount: 0,
        graphqlRemaining: null
      }))
    });
  if (url.pathname.endsWith('/snapshot')) {
    const snapshot = createDemoSnapshot();
    const session = {
      ...snapshot.sessions[0],
      sessionId: 'live',
      title: 'Shipping',
      source: 'metadata',
      archived: false,
      removed: false,
      repoFullName: 'org/busy',
      branchName: '2-0-2-ship',
      pullRequests: [],
      state: 'running'
    };
    return Response.json({
      ...snapshot,
      workspaceId: 'ws',
      workspaceSlug: 'owner',
      sessions: [session, {...session, sessionId: 'other', repoFullName: 'Org/Next'}]
    });
  }
  if (!url.pathname.endsWith('/roadmap')) return new Response(null, {status: 503});
  const repository = url.searchParams.get('repo');
  const number = url.searchParams.get('plan');
  if (number)
    return Response.json({
      ...metadata,
      repository,
      number,
      plan: {filename: '2-0-2-ship.md', branch: 'main', commitOid: revision}
    });
  reads.push(String(repository));
  const data = roadmapWithTasks(
    ['First task', 'Ship changes'].map((title, i) => ({number: `2.0.${i + 1}`, title, state: 'open', requires: []}))
  );
  return Response.json({
    ...metadata,
    repository,
    oid: 'file',
    commitOid: revision,
    path: 'docs/roadmap.md',
    markdown: lines.join('\n'),
    export: data
  });
}

Given('a task link to the second entry with a running session', () => {
  cleanup();
  globalThis.localStorage.clear();
  const reads: string[] = [];
  globalThis.history.replaceState(null, '', '#org/busy/2.0.2');
  const read = async (input: RequestInfo | URL) => appResponse(new URL(String(input), 'http://localhost'), reads);
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  return {reads};
});
When('the operator opens a linked task menu', async (state) => {
  render(createElement(StudioPage, {isDemo: false, workspaceSlug: 'owner', roadmap: true}));
  const title = await screen.findByRole('button', {name: /2\.0\.2 Ship changes/, pressed: true});
  fireEvent.contextMenu(title);
  await screen.findByRole('menu');
  return state;
});
Then('the menu offers the source, active Lody session and matching ExecPlan', async (state) => {
  const plan = await screen.findByRole('menuitem', {name: /View ExecPlan/});
  expect(plan.getAttribute('href')).toBe(`https://github.com/org/busy/blob/${revision}/docs/execplans/2-0-2-ship.md`);
  expect(screen.getByText('View roadmap entry on GitHub').getAttribute('href')).toEndWith(
    '/docs/roadmap.md?plain=1#L6'
  );
  expect(screen.getByText('Open session in Lody').getAttribute('href')).toBe('https://lody.ai/owner/sessions/live');
  return state;
});
Then('copying includes both preambles and only the selected task', async (state) => {
  fireEvent.click(screen.getByText('Copy entry with context'));
  await screen.findByText('Task 2.0.2 copied');
  expect(screen.queryByRole('menu')).toBeNull();
  expect(await navigator.clipboard.readText()).toBe([...lines.slice(0, 4), lines.slice(5).join('\n')].join('\n\n'));
  return state;
});
Then('copying a different task stacks two independently dismissible notifications', async (state) => {
  fireEvent.click(screen.getByRole('button', {name: 'Actions for task 2.0.1'}));
  fireEvent.click(await screen.findByRole('menuitem', {name: 'Copy entry with context'}));
  await screen.findByText('Task 2.0.1 copied');
  const buttons = screen.getAllByRole('button', {name: 'Dismiss notification'});
  expect(buttons).toHaveLength(2);
  fireEvent.click(buttons[0]!);
  expect(screen.queryByText('Task 2.0.2 copied')).toBeNull();
  expect(screen.getByText('Task 2.0.1 copied')).toBeTruthy();
  fireEvent.click(buttons[1]!);
  return state;
});
Then('the repository filters hide and restore each status without more roadmap reads', (state) => {
  const picker = screen.getByLabelText<HTMLSelectElement>('Repository');
  for (const [label, repo] of Object.entries({
    'In flight': 'next',
    Complete: 'done',
    Unavailable: 'missing',
    Ready: 'busy',
    Blocked: 'blocked'
  })) {
    const button = screen.getByRole('button', {name: label});
    fireEvent.click(button);
    expect(picker.querySelector(`option[value="org/${repo}"]`)).toBeNull();
    fireEvent.click(button);
    expect(picker.querySelector(`option[value="org/${repo}"]`)).toBeTruthy();
  }
  expect(state.reads).toEqual(['org/busy']);
  return state;
});

When('the operator copies via the keyboard menu with clipboard access denied', async (state) => {
  render(createElement(StudioPage, {isDemo: false, workspaceSlug: 'owner', roadmap: true}));
  const title = await screen.findByRole('button', {name: /2\.0\.2 Ship changes/, pressed: true});
  fireEvent.keyDown(title, {key: 'F10', shiftKey: true});
  const item = await screen.findByRole('menuitem', {name: 'Copy entry with context'});
  const write = spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('Denied'));
  try {
    fireEvent.keyDown(item, {key: 'Enter'});
    expect(write).toHaveBeenCalledTimes(1);
  } finally {
    write.mockRestore();
  }
  return state;
});
Then('the menu closes and a dismissible toast reports the failed copy', async (state) => {
  await screen.findByText(/Could not copy task 2\.0\.2/);
  expect(screen.queryByRole('menu')).toBeNull();
  fireEvent.click(screen.getByRole('button', {name: 'Dismiss notification'}));
  expect(screen.queryByText(/Could not copy task/)).toBeNull();
  return state;
});

When('a pending ExecPlan check confirms there is no plan', async (state) => {
  render(createElement(StudioPage, {isDemo: false, workspaceSlug: 'owner', roadmap: true}));
  const button = await screen.findByRole('button', {name: 'Actions for task 2.0.2'});
  const pending = Promise.withResolvers<Response>();
  const fetch = globalThis.fetch;
  const read = (input: RequestInfo | URL, init?: RequestInit) =>
    String(input).includes('plan=') ? pending.promise : fetch(input, init);
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  fireEvent.click(button);
  const status = await screen.findByText('Checking for ExecPlan…');
  expect(status.classList.contains('text-neutral')).toBe(true);
  pending.resolve(Response.json({workspaceId: 'ws', repository: 'org/busy', number: '2.0.2', plan: null}));
  return state;
});
Then('the menu drops the pending status without a warning', async (state) => {
  await waitFor(() => expect(screen.queryByText(/ExecPlan/) === null).toBe(true));
  expect(screen.getByRole('menu')).toBeTruthy();
  fireEvent.keyDown(screen.getByRole('menu'), {key: 'Escape'});
  return state;
});
Then('a subsequent lookup failure shows a warning', async (state) => {
  globalThis.fetch = Object.assign(async () => new Response(null, {status: 503}), {preconnect: () => null});
  fireEvent.click(screen.getByRole('button', {name: 'Actions for task 2.0.2'}));
  const warning = await screen.findByText('ExecPlan lookup unavailable');
  expect(warning.classList.contains('text-warning-content')).toBe(true);
  return state;
});

When('the operator opens the graph task menu', async (state) => {
  render(createElement(StudioPage, {isDemo: false, workspaceSlug: 'owner', roadmap: true}));
  fireEvent.click(await screen.findByText('Dependency Graph (DAG)'));
  const node = await screen.findByRole('link', {name: /2\.0\.2 Ship changes/});
  fireEvent.contextMenu(node);
  await screen.findByRole('menu');
  return state;
});

When('the operator selects another task twice and changes project', async (state) => {
  render(createElement(StudioPage, {isDemo: false, workspaceSlug: 'owner', roadmap: true}));
  const first = await screen.findByRole('button', {name: /2\.0\.1 First task/});
  fireEvent.click(first);
  fireEvent.click(first);
  fireEvent.change(screen.getByLabelText('Repository'), {target: {value: 'org/next'}});
  await waitFor(() => expect(globalThis.location.hash).toBe('#org/next'));
  return state;
});
Then('Back and Forward retrace each distinct selection', async (state) => {
  const history = globalThis.history;
  const steps = [
    ['back', '#org/busy/2.0.1', /First task/],
    ['back', '#org/busy/2.0.2', /Ship changes/],
    ['forward', '#org/busy/2.0.1', /First task/],
    ['forward', '#org/next', /First task/]
  ] as const;
  for (const [direction, hash, name] of steps) {
    history[direction]();
    await waitFor(() => expect(globalThis.location.hash).toBe(hash));
    await screen.findByRole('button', {name, pressed: true});
  }
  return state;
});

When('the operator visits another project and saves graph and filter choices', async (state) => {
  render(createElement(StudioPage, {isDemo: false, workspaceSlug: 'owner', roadmap: true}));
  await screen.findByRole('button', {name: /Ship changes/});
  fireEvent.change(screen.getByLabelText('Repository'), {target: {value: 'org/next'}});
  await waitFor(() => expect(state.reads).toContain('org/next'));
  fireEvent.click(await screen.findByText('Dependency Graph (DAG)'));
  fireEvent.click(screen.getByRole('button', {name: 'Blocked'}));
  fireEvent.click(screen.getByRole('button', {name: 'ready'}));
  cleanup();
  return state;
});
Then('a fresh visit restores the project and view settings', async (state) => {
  globalThis.history.replaceState(null, '', '/studio/roadmap');
  render(createElement(StudioPage, {isDemo: false, workspaceSlug: 'owner', roadmap: true}));
  await screen.findByText('Dependency Graph (DAG)');
  expect(screen.getByLabelText<HTMLSelectElement>('Repository').value).toBe('org/next');
  for (const name of ['Dependency Graph (DAG)', 'Blocked', 'ready']) {
    expect(screen.getByRole('button', {name, pressed: true})).toBeTruthy();
  }
  cleanup();
  return state;
});
Then('an explicit project link overrides the remembered project', async (state) => {
  globalThis.history.replaceState(null, '', '#org/busy/2.0.2');
  render(createElement(StudioPage, {isDemo: false, workspaceSlug: 'owner', roadmap: true}));
  await screen.findByText('Dependency Graph (DAG)');
  expect(screen.getByLabelText<HTMLSelectElement>('Repository').value).toBe('org/busy');
  return state;
});

When('the operator turns on Unlock potential', async (state) => {
  render(createElement(StudioPage, {isDemo: false, workspaceSlug: 'owner', roadmap: true}));
  fireEvent.click(await screen.findByRole('button', {name: 'Unlock potential', pressed: false}));
  return state;
});
Then('the ledger shows one immediate unlock in another project', (state) => {
  expect(screen.getByLabelText<HTMLSelectElement>('Unlock outlook').value).toBe('Immediate');
  expect(screen.getByText('Unlock potential 1 · 1 immediate · 1 later')).toBeTruthy();
  fireEvent.click(screen.getByText('Immediately ready · 1'));
  expect(screen.getByText('org/next/1.1.1').getAttribute('href')).toBe('#org/next/1.1.1');
  return state;
});
Then('the graph includes later and discounted work only in the corresponding outlook', (state) => {
  fireEvent.click(screen.getByText('Dependency Graph (DAG)'));
  expect(screen.getByRole('link', {name: /Ship changes.*Unlock potential 1 /})).toBeTruthy();
  const outlook = screen.getByLabelText('Unlock outlook');
  fireEvent.change(outlook, {target: {value: 'Ambitious'}});
  expect(screen.getByRole('link', {name: /Ship changes.*Unlock potential 2 /})).toBeTruthy();
  fireEvent.change(outlook, {target: {value: 'Ikarean'}});
  expect(screen.getByRole('link', {name: /Ship changes.*Unlock potential 2\.5 /})).toBeTruthy();
  return state;
});
Then('switching off the overlay restores the graph without fetching other projects', (state) => {
  fireEvent.click(screen.getByRole('button', {name: 'Unlock potential', pressed: true}));
  expect(screen.queryByRole('link', {name: /Unlock potential/})).toBeNull();
  expect(screen.getByRole('link', {name: /Ship changes, in flight/})).toBeTruthy();
  expect(state.reads).toEqual(['org/busy']);
  return state;
});

When('the operator opens the project alone and follows a portfolio leader', async (state) => {
  globalThis.history.replaceState(null, '', '#org/busy');
  render(createElement(StudioPage, {isDemo: false, workspaceSlug: 'owner', roadmap: true}));
  await screen.findByRole('button', {name: /First task/, pressed: true});
  fireEvent.click(screen.getByRole('button', {name: 'Unlock potential', pressed: false}));
  const heading = screen.getByRole('heading', {name: 'Portfolio leaders'});
  const leader = within(heading.closest('section') ?? heading).getByRole('link', {name: /2\.0\.2/});
  expect(leader.getAttribute('href')).toBe('#org/busy/2.0.2');
  fireEvent.click(leader);
  await screen.findByRole('button', {name: /Ship changes/, pressed: true});
  return state;
});
Then('Back restores the task that was on screen', async (state) => {
  globalThis.history.back();
  await waitFor(() => expect(globalThis.location.hash).toBe('#org/busy/2.0.1'));
  await screen.findByRole('button', {name: /First task/, pressed: true});
  return state;
});
