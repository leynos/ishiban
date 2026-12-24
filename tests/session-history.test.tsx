/** @file Verify session history frames and family annotations in the viewer. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, fireEvent, render, screen, within} from '@testing-library/react';
import type {Session, Snapshot} from '../src/contracts';
import {createDemoSnapshot} from '../src/demo';
import {Conversation} from '../src/ui/session-viewer/history';
import {SessionViewer} from '../src/ui/session-viewer/viewer';

const fetchBeforeTest = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = fetchBeforeTest;
  cleanup();
});
const entry = {index: 1, id: 'one', role: 'user', author: null, timestamp: null, text: '<mark>literal</mark>'};
const selection = createDemoSnapshot().sessions[0];
if (!selection) throw new Error('Expected one sample session');
const session = {...selection, sessionId: 'one/child', lastEventId: 12};
const expected = {
  workspaceId: 'w1',
  sessionId: session.sessionId,
  revision: 12,
  total: 1,
  hasMore: false,
  entries: [entry],
  turnEvidence: {},
  undecoratedTurnIds: []
};
/** A source on another machine sends no total. */
type HistoryFrame = Omit<typeof expected, 'total'> & {readonly total: number | null};
/** Build a conversation of a given length. */
function messages(count: number) {
  return Array.from({length: count}, (_, index) => ({...entry, index, id: `m${index}`, text: `Message ${index}`}));
}
/** Provide a frame without contacting a real session. */
function open(frame: HistoryFrame, owner: Pick<Session, 'supportedActions' | 'providerInstance'> = {}) {
  const spy = mock(() => Promise.resolve(Response.json(frame)));
  globalThis.fetch = Object.assign(spy, {preconnect: () => null});
  render(<Conversation session={{...session, ...owner}} workspaceId="w1" isDemo={false} />);
  return spy;
}
it.each([
  {workspaceId: 'other'},
  {sessionId: 'other'},
  {revision: 11},
  {total: 0},
  {total: 300, entries: messages(251)},
  {total: null, entries: messages(251)}
])('rejects a foreign or inconsistent history frame %j', async (patch) => {
  open({...expected, ...patch});
  expect(await screen.findByText(/History unavailable/)).toBeTruthy();
  expect(screen.queryByText(entry.text)).toBeNull();
});
it.each([
  ['unbound:', [], /No source is registered/],
  ['source:peer', ['agent' as const], /does not offer message history/],
  ['source:peer', undefined, /does not offer message history/]
])('sends no request for %s with actions %j', (providerInstance, supportedActions, notice) => {
  const spy = open(expected, {providerInstance, supportedActions});
  expect([spy.mock.calls.length, screen.getByRole('status').textContent]).toEqual([0, expect.stringMatching(notice)]);
});

it('separates a verified empty history from an unavailable one', async () => {
  open({...expected, total: 0, entries: []});
  expect(await screen.findByText('This session has no visible messages.')).toBeTruthy();
  expect(screen.queryByText(/History unavailable/)).toBeNull();
});

it('renders a conversation at the 250-message limit', async () => {
  open({...expected, total: 250, entries: messages(250)});
  expect(await screen.findAllByRole('article')).toHaveLength(250);
  expect(screen.getByText('250 matches · 250 loaded of 250')).toBeTruthy();
});

it.each([
  [true, '1 matches · 1 loaded · older messages not shown'],
  [false, '1 matches · 1 loaded']
])('describes an uncounted conversation when hasMore is %p', async (hasMore, count) => {
  open({...expected, total: null, hasMore});
  expect(await screen.findByText(count)).toBeTruthy();
});

it('asks the source again when the operator reloads messages', async () => {
  const spy = open(expected);
  await screen.findByText(entry.text);
  fireEvent.click(screen.getByRole('button', {name: 'Reload messages'}));
  expect(await screen.findByText(entry.text)).toBeTruthy();
  const urls = spy.mock.calls.map((call: unknown[]) => String(call[0]));
  expect(urls).toEqual([expect.not.stringContaining('refresh'), expect.stringMatching(/&refresh=1$/)]);
});

it('encodes a raw child ID in a query and renders prose literally', async () => {
  const spy = open(expected);
  expect(await screen.findByText(entry.text)).toBeTruthy();
  expect(document.querySelector('mark')).toBeNull();
  expect(spy).toHaveBeenCalledWith(
    '/api/v1/studio/history?workspaceId=w1&sessionId=one%2Fchild&revision=12',
    expect.objectContaining({cache: 'no-store'})
  );
});

it('links exact matching turn evidence to messages without guessing for other IDs', async () => {
  const frame = {
    ...expected,
    total: 3,
    entries: [
      {
        ...entry,
        id: 'failed',
        text: 'Failed reply',
        role: 'assistant',
        author: {name: 'Agent', turnId: 'assistant:one'}
      },
      {...entry, id: 'active', text: 'Active reply', role: 'assistant', author: {name: 'Agent', turnId: 'two'}},
      {...entry, id: 'other', text: 'Other reply', role: 'assistant', author: {name: 'Agent', turnId: 'unknown'}}
    ]
  };
  const withTurns = {
    ...session,
    latestTurn: {
      userTurnId: 'one',
      assistantTurnId: 'assistant:one',
      state: 'failed',
      durationMs: 1200,
      error: 'Provider timed out'
    },
    activeTurns: [{userTurnId: 'two', state: 'running'}]
  };
  const spy = mock(() => Promise.resolve(Response.json(frame)));
  globalThis.fetch = Object.assign(spy, {preconnect: () => null});
  render(<Conversation session={withTurns} workspaceId="w1" isDemo={false} />);
  expect(await screen.findByText('Failed reply')).toBeTruthy();
  const articles = screen.getAllByRole('article');
  expect(articles[0]?.textContent).toContain('failed');
  expect(articles[0]?.textContent).toContain('1.2');
  expect(articles[0]?.textContent).toContain('Provider timed out');
  expect(articles[1]?.textContent).toContain('running');
  expect(articles[2]?.textContent).not.toContain('failed');
  expect(articles[2]?.textContent).not.toContain('running');
});

it('links a visible older reply to exact retained turn evidence', async () => {
  const frame = {
    ...expected,
    total: 2,
    entries: [
      {
        ...entry,
        id: 'older',
        role: 'assistant',
        text: 'Earlier reply',
        author: {name: 'Agent', turnId: 'assistant:old'}
      },
      {...entry, id: 'unmatched', role: 'assistant', text: 'Other reply', author: {name: 'Agent', turnId: 'unknown'}}
    ],
    turnEvidence: {
      'assistant:old': {
        userTurnId: 'old',
        assistantTurnId: 'assistant:old',
        state: 'failed',
        durationMs: 2500,
        error: 'Earlier failure'
      }
    }
  };
  const read = mock(() => Promise.resolve(Response.json(frame)));
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  render(<Conversation session={{...session, latestTurn: null, activeTurns: []}} workspaceId="w1" isDemo={false} />);
  expect(await screen.findByText('Earlier reply')).toBeTruthy();
  const articles = screen.getAllByRole('article');
  expect(articles[0]?.textContent).toContain('failed');
  expect(articles[0]?.textContent).toContain('2.5');
  expect(articles[0]?.textContent).toContain('Earlier failure');
  expect(articles[1]?.textContent).not.toContain('failed');
  expect(articles[1]?.textContent).not.toContain('Earlier failure');
});

it('suppresses undecorated assistant IDs while retaining exact public turn matches', async () => {
  const reply = {...entry, role: 'assistant'};
  const frame = {
    ...expected,
    total: 4,
    entries: [
      {...reply, id: 'ambiguous-latest', text: 'Ambiguous latest', author: {name: 'Agent', turnId: 'assistant:shared'}},
      {
        ...reply,
        id: 'ambiguous-active',
        text: 'Ambiguous active',
        author: {name: 'Agent', turnId: 'assistant:active-shared'}
      },
      {...reply, id: 'exact-latest', text: 'Exact latest', author: {name: 'Agent', turnId: 'latest'}},
      {...reply, id: 'exact-active', text: 'Exact active', author: {name: 'Agent', turnId: 'exact-active'}}
    ],
    undecoratedTurnIds: ['assistant:shared', 'assistant:active-shared']
  };
  const withTurns = {
    ...session,
    latestTurn: {userTurnId: 'latest', assistantTurnId: 'assistant:shared', state: 'failed', error: 'Latest failure'},
    activeTurns: [
      {userTurnId: 'active', assistantTurnId: 'assistant:active-shared', state: 'running'},
      {userTurnId: 'exact-active', state: 'running'}
    ]
  };
  const read = mock(() => Promise.resolve(Response.json(frame)));
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  render(<Conversation session={withTurns} workspaceId="w1" isDemo={false} />);
  expect(await screen.findByText('Ambiguous latest')).toBeTruthy();
  const articles = screen.getAllByRole('article');
  expect(articles[0]?.textContent).not.toContain('failed');
  expect(articles[0]?.textContent).not.toContain('Latest failure');
  expect(articles[1]?.textContent).not.toContain('running');
  expect(articles[2]?.textContent).toContain('failed');
  expect(articles[2]?.textContent).toContain('Latest failure');
  expect(articles[3]?.textContent).toContain('running');
});

it('renders an explicit system completion as literal visible text', async () => {
  const text = '{"type":"operation_completion","completion":{"status":"completed"}}';
  open({...expected, entries: [{...entry, role: 'system', id: 'completion', text}]});
  expect(await screen.findByText(text)).toBeTruthy();
  expect(document.querySelector('code')).toBeNull();
});

const childAnnotation = {status: 'blocked' as const, note: 'Child blocker', updatedAt: '2026-12-09T20:11:00Z'};
const rootAnnotation = {status: 'prioritized' as const, note: 'Parent priority', updatedAt: '2026-12-09T20:12:00Z'};

/** Open a joined family without contacting a live observer or history reader. */
function openFamily(annotations: Snapshot['taskAnnotations']): void {
  const snapshot = createDemoSnapshot();
  const sample = snapshot.sessions[0];
  if (!sample) throw new Error('Expected a demo session');
  const parent = {...sample, sessionId: 'parent', parentSessionId: null, title: 'Parent task'};
  const child = {...sample, sessionId: 'child', parentSessionId: 'parent', title: 'Child task'};
  render(<SessionViewer demo={{...snapshot, sessions: [parent, child], taskAnnotations: annotations}} />);
  fireEvent.click(screen.getByRole('button', {name: /Parent task/u}));
}

it('shows an annotated former root when the current root has no annotation', () => {
  openFamily({child: childAnnotation});
  const child = screen.getByRole('region', {name: 'Child task (child)'});
  expect(within(child).getByText('blocked')).toBeTruthy();
  expect(within(child).getByText('Child blocker')).toBeTruthy();
});

it('keeps a child annotation visible alongside the current root annotation', () => {
  openFamily({parent: rootAnnotation, child: childAnnotation});
  const parent = screen.getByRole('region', {name: 'Parent task (parent)'});
  const child = screen.getByRole('region', {name: 'Child task (child)'});
  expect(within(parent).getByText('prioritized')).toBeTruthy();
  expect(within(parent).getByText('Parent priority')).toBeTruthy();
  expect(within(child).getByText('blocked')).toBeTruthy();
  expect(within(child).getByText('Child blocker')).toBeTruthy();
});
