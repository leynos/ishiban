/** @file Verify automation evidence decorates only its idle family member. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type {Session, Snapshot} from '../src/contracts';
import {Board} from '../src/ui/board';
import {markFacts} from '../src/ui/session-mark';
import {createBoardSnapshot, familyOf, firstSession, followingSnapshot, markByTitle} from './board-fixtures';

afterEach(cleanup);

/** Build one session whose source list contains an active Lody automation. */
function automationSession(changes: Partial<Session> = {}): Session {
  return {
    ...firstSession(createBoardSnapshot()),
    sessionId: 'automation-idle',
    title: 'Automation idle',
    state: 'awaiting_background',
    hasBackgroundTask: true,
    backgroundTaskSources: ['automation'],
    latestTurn: null,
    ...changes
  };
}

it('shows the automation cue only on idle activity with explicit automation evidence', () => {
  const sessions = [
    automationSession(),
    automationSession({sessionId: 'mixed', title: 'Mixed idle', backgroundTaskSources: ['schedule', 'automation']}),
    automationSession({sessionId: 'plain', title: 'Plain idle', state: 'idle'}),
    automationSession({sessionId: 'schedule', title: 'Schedule idle', backgroundTaskSources: ['schedule']}),
    automationSession({sessionId: 'inactive', title: 'Inactive automation', hasBackgroundTask: false}),
    automationSession({sessionId: 'running', title: 'Running automation', state: 'running'}),
    automationSession({sessionId: 'waiting', title: 'Waiting automation', state: 'waiting'}),
    automationSession({sessionId: 'unknown', title: 'Unknown automation', state: 'unknown'}),
    automationSession({sessionId: 'retained', title: 'Retained automation', freshness: 'unavailable'})
  ];
  render(<Board connection="Connected" snapshot={followingSnapshot(sessions)} />);

  for (const title of ['Automation idle', 'Mixed idle', 'Plain idle', 'Retained automation']) {
    const mark = screen.getByRole('button', {name: new RegExp(title, 'u')});
    expect(mark.getAttribute('data-idle-automation')).toBe('true');
    expect(mark.getAttribute('aria-label')).toContain('Lody automation evidence');
  }
  for (const title of [
    'Schedule idle',
    'Inactive automation',
    'Running automation',
    'Waiting automation',
    'Unknown automation'
  ]) {
    expect(screen.getByRole('button', {name: new RegExp(title, 'u')}).hasAttribute('data-idle-automation')).toBe(false);
  }
  expect(screen.getByRole('button', {name: /Retained automation/u}).getAttribute('aria-label')).toContain('retained');
  expect(screen.getByText(/striped idle tile: Lody automation evidence/u)).toBeTruthy();
});

it('updates idle, running, idle without changing the automation source or keyboard access', async () => {
  const user = userEvent.setup();
  const initial = followingSnapshot([automationSession({state: 'idle', lastEventId: 20})]);
  const {rerender} = render(<Board connection="Connected" snapshot={initial} />);
  expect(markByTitle('Automation idle').getAttribute('data-idle-automation')).toBe('true');
  const changed = (state: Session['state'], cursor: number): Snapshot => ({
    ...initial,
    cursor,
    sessions: [automationSession({state, lastEventId: cursor})]
  });
  rerender(<Board connection="Connected" snapshot={changed('running', 21)} />);
  expect(markByTitle('Automation idle').classList.contains('activity-running')).toBe(true);
  expect(markByTitle('Automation idle').querySelector('.session-mark__glyph')?.textContent).toBe('↗');
  expect(markByTitle('Automation idle').hasAttribute('data-idle-automation')).toBe(false);
  rerender(<Board connection="Connected" snapshot={changed('idle', 22)} />);
  expect(markByTitle('Automation idle').getAttribute('data-idle-automation')).toBe('true');
  markByTitle('Automation idle').focus();
  await user.keyboard('{Enter}');
  expect(markByTitle('Automation idle').getAttribute('aria-expanded')).toBe('true');
});

it('uses automation evidence from the selected family member', () => {
  const root = automationSession({
    sessionId: 'root',
    title: 'Root',
    hasBackgroundTask: false,
    backgroundTaskSources: []
  });
  const child = automationSession({sessionId: 'child', title: 'Child', parentSessionId: 'root'});
  const generation = followingSnapshot([root, child]).collector;
  const selectedChild = markFacts(
    'example/repo',
    familyOf(root, {activity: child, members: [root, child]}),
    generation
  );
  const selectedRoot = markFacts('example/repo', familyOf(root, {activity: root, members: [root, child]}), generation);
  expect(selectedChild.hasIdleAutomation).toBe(true);
  expect(selectedRoot.hasIdleAutomation).toBe(false);
});

it('qualifies automation evidence independently of the activity reading', () => {
  const current = automationSession({source: 'persisted', freshness: 'synced', lastEvidenceGeneration: 4});
  const label = (changes: Partial<Session>) =>
    markFacts('example/repo', familyOf({...current, ...changes}), 4).automationLabel;
  const unavailable = 'Lody automation evidence (retained; freshness unavailable)';
  const carried = 'Lody automation evidence (retained from an earlier generation)';
  expect(label({})).toBe('Lody automation evidence');
  expect(label({freshness: 'unavailable'})).toBe(unavailable);
  expect(label({lastEvidenceGeneration: 3})).toBe(carried);
  expect(label({source: 'metadata', lastEvidenceGeneration: 3})).toBe(carried);
  expect(label({activitySource: 'lazy', lastEvidenceGeneration: 3})).toBe(carried);
  expect(label({activitySource: 'collector', providerInstance: 'peer:offline'})).toBe(unavailable);
});

it('uses the automation owner’s generation when the primary collector differs', () => {
  const session = automationSession({
    source: 'persisted',
    freshness: 'synced',
    providerInstance: 'peer',
    isPrimarySource: false,
    lastEvidenceGeneration: 4
  });
  const base = followingSnapshot([session]).collector;
  const peer = {...base, providerInstance: 'peer', generation: 4};
  const collector = {...base, generation: 7, sources: [peer]};
  const facts = markFacts('example/repo', familyOf(session), collector);
  expect(facts.automationLabel).toBe('Lody automation evidence');
  const unavailable = markFacts('example/repo', familyOf(session), {...collector, sources: []});
  expect(unavailable.automationLabel).toContain('freshness unavailable');
});

it('keeps failure styling and accessible automation evidence on idle tiles and list rows', async () => {
  const failed = automationSession({latestTurn: {userTurnId: 'turn', state: 'failed'}});
  const user = userEvent.setup();
  render(<Board connection="Connected" snapshot={followingSnapshot([failed])} />);
  const tile = markByTitle('Automation idle');
  expect(tile.getAttribute('data-last-turn-failed')).toBe('true');
  expect(tile.hasAttribute('data-idle-automation')).toBe(false);
  expect(tile.querySelector('.session-mark__condition')?.textContent).toBe('!');
  expect(tile.querySelector('.session-mark__glyph')?.textContent).toBe('○');
  expect(tile.getAttribute('aria-label')).toContain('Lody automation evidence');
  await user.click(screen.getByRole('button', {name: 'List'}));
  const row = markByTitle('Automation idle');
  expect(row.classList.contains('session-list-item--failed')).toBe(true);
  expect(row.hasAttribute('data-idle-automation')).toBe(false);
  expect(row.textContent).toContain('Lody automation evidence');
});
