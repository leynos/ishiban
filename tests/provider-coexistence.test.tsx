/**
 * @file Replay a mixed-provider migration through the live board.
 * Run only when ISHIBAN_COEXISTENCE and ISHIBAN_COEXISTENCE_RESULT are set.
 * Render the capture from tests/test_provider_coexistence.py with src/ui/board
 * to check that sessions retain their owners across outages and rollback.
 */
import {expect, it} from 'bun:test';
import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import {Schema} from 'effect';
import type {BoardStore} from '../src/board-feed';
import {CollectorSchema, CursorSchema, SessionSchema, SnapshotSchema, type Snapshot} from '../src/contracts';
import {Board} from '../src/ui/board';
import {commandParents} from '../src/ui/issue-studio/command-parents';
import {Conversation} from '../src/ui/session-viewer/history';
import {markByTitle, requireSnapshot} from './board-fixtures';
import {withBoardReplay} from './board-replay-fixture';
import {writeCapturedText} from './capture-writer';
import type {ControlledEventSource} from './controlled-event-source';

const {ISHIBAN_COEXISTENCE: input, ISHIBAN_COEXISTENCE_RESULT: output} = Bun.env;
const Frame = Schema.Struct({
  cursor: CursorSchema,
  workspaceId: Schema.String,
  sessionId: Schema.optionalKey(Schema.String),
  receivedAt: Schema.optionalKey(Schema.String),
  projection: Schema.Union([CollectorSchema, SessionSchema])
});
const Capture = Schema.Struct({
  initial: SnapshotSchema,
  recovered: SnapshotSchema,
  rollback: SnapshotSchema,
  agent: Schema.Unknown,
  history: Schema.Unknown,
  events: Schema.Array(Frame)
});

/** Locate the turn by public identity, so a collision cannot hide a cross-provider update. */
function turnId(snapshot: Snapshot, id: string | null) {
  return snapshot.sessions.find((row) => row.sessionId === id)?.latestTurn?.userTurnId;
}

/** Read the only secondary source to distinguish peer health from hosted progress. */
function peerPhase(snapshot: Snapshot) {
  return snapshot.collector.sources?.[0]?.state ?? 'missing';
}

/** Apply real source and session frames and verify health changes stay quiet. */
function replay(source: ControlledEventSource, store: BoardStore, capture: typeof Capture.Type) {
  const view = render(<Board snapshot={requireSnapshot(store)} connection="Connected" />);
  const phases: string[] = [];
  expect(markByTitle('Hosted A').getAttribute('data-session-id')).toBe('child');
  const peer = markByTitle('Simulated C').getAttribute('data-session-id');
  expect(peer).not.toBe('child');
  expect(turnId(capture.initial, peer)).toBe('turn');
  for (const frame of capture.events) {
    source.send(frame.sessionId ? 'observation' : 'source', frame, frame.cursor);
    const snapshot = requireSnapshot(store);
    expect(snapshot.cursor).toBe(frame.cursor);
    expect(snapshot.collector.state).toBe('following');
    phases.push(peerPhase(snapshot));
    view.rerender(<Board snapshot={snapshot} connection="Connected" />);
    expect(markByTitle('Simulated C').getAttribute('data-update-revision')).toBeNull();
    if (frame.sessionId === 'sibling') {
      expect(peerPhase(snapshot)).toBe('disconnected');
      expect(turnId(snapshot, 'sibling')).toBe('healthy-progress');
      expect(markByTitle('Hosted B').getAttribute('data-update-revision')).toBe(String(frame.cursor));
    }
  }
  expect(requireSnapshot(store)).toEqual(capture.recovered);
  expect(turnId(requireSnapshot(store), 'sibling')).toBe('healthy-progress');
  expect(phases.filter((phase, index) => phase !== phases[index - 1])).toEqual([
    'disconnected',
    'connecting',
    'following'
  ]);
  expect(peerPhase(capture.rollback)).toBe('stopped');
  expect(turnId(capture.rollback, 'sibling')).toBe('healthy-progress');
  expect(turnId(requireSnapshot(store), peer)).toBe('recovered-turn');
  expect(turnId(requireSnapshot(store), 'child')).toBe('hosted-turn');
  expect(turnId(capture.rollback, peer)).toBe('after-return');
  expect(turnId(capture.rollback, 'child')).toBe('hosted-turn');
  view.rerender(<Board snapshot={capture.rollback} connection="Connected" />);
  expect(view.container.querySelector('[data-update-revision]')).toBeNull();
  return view.container;
}

/** Inspect retired and active owners without granting either the other's reads. */
async function inspect({initial, rollback}: typeof Capture.Type): Promise<void> {
  fireEvent.click(markByTitle('Simulated C'));
  expect(screen.getByText('Agent details unsupported.')).toBeTruthy();
  expect(screen.getByText('Session destination unavailable.')).toBeTruthy();
  fireEvent.click(markByTitle('Hosted A resumed'));
  expect(await screen.findByText('Agent details unavailable.')).toBeTruthy();
  expect(screen.queryByText('hosted-agent')).toBeNull();
  const alias = initial.collector.sources?.[0]?.providerInstance;
  expect(alias).toMatch(/^source:[a-f0-9]{64}$/u);
  expect(rollback.collector.sources?.[0]?.providerInstance).toBe(alias);
  expect(rollback.sessions.filter((row) => row.providerInstance === alias)).toHaveLength(2);
}

/** Show the peer's translated reply in the real viewer, then refuse it after the peer retires. */
async function converse({initial, rollback}: typeof Capture.Type, peer: string): Promise<void> {
  const find = (snapshot: Snapshot) => {
    const row = snapshot.sessions.find((session) => session.sessionId === peer);
    if (!row) throw new Error('The peer session must remain on the board.');
    return row;
  };
  cleanup();
  const view = render(<Conversation session={find(initial)} workspaceId={initial.workspaceId} isDemo={false} />);
  expect(await screen.findByText('Peer reply')).toBeTruthy();
  view.rerender(<Conversation session={find(rollback)} workspaceId={rollback.workspaceId} isDemo={false} />);
  expect(screen.getByRole('status').textContent).toContain('does not offer message history');
  expect(screen.queryByText('Peer reply')).toBeNull();
}

/** Name only hosted sessions as command parents, although the peer shares both upstream IDs. */
function checkParents(capture: typeof Capture.Type): void {
  for (const snapshot of [capture.initial, capture.recovered, capture.rollback]) {
    const parents = commandParents(snapshot.sessions, snapshot);
    const hosted = snapshot.sessions.filter((row) => row.title.startsWith('Hosted'));
    expect(parents.map((parent) => parent.sessionId).toSorted()).toEqual(hosted.map((row) => row.sessionId).toSorted());
    expect(parents.every((parent) => parent.externalId === parent.sessionId)).toBe(true);
    expect(snapshot.sessions.length).toBeGreaterThan(hosted.length);
  }
}

it.skipIf(!input || !output)('retains public owners through outage, replay and hosted rollback', async () => {
  if (!input || !output) throw new Error('The Python migration scenario must supply the capture paths.');
  const capture = Schema.decodeUnknownSync(Capture)(await Bun.file(input).json());
  const {workspaceId, sessions} = capture.rollback;
  checkParents(capture);
  const child = sessions.find((session) => session.sessionId === 'child');
  if (!child) throw new Error('The hosted child must survive rollback.');
  const query = new URLSearchParams({sessionId: child.sessionId, workspaceId, lastEventId: String(child.lastEventId)});
  const agentPath = `/api/v1/session-agent?${query}`;
  const peer = capture.initial.sessions.find((session) => session.title.includes('Simulated C'));
  if (!peer) throw new Error('The mixed board must contain the peer session.');
  const selection = new URLSearchParams({
    workspaceId,
    sessionId: peer.sessionId,
    revision: String(peer.lastEventId)
  });
  const historyPath = `/api/v1/studio/history?${selection}`;
  await withBoardReplay(
    capture.initial,
    async ({source, store, requests}) => {
      const container = replay(source, store, capture);
      await inspect(capture);
      expect(requests).toEqual(['/api/v1/snapshot', agentPath]);
      const ids = Array.from(container.querySelectorAll('[data-session-id]'), (mark) =>
        mark.getAttribute('data-session-id')
      );
      await converse(capture, peer.sessionId);
      expect(requests).toEqual(['/api/v1/snapshot', agentPath, historyPath]);
      writeCapturedText(output, JSON.stringify(ids.toSorted()));
    },
    new Map([
      [agentPath, capture.agent],
      [historyPath, capture.history]
    ])
  );
});
