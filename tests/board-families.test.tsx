/** @file Verify one stable board mark combines root workflow and latest-tab activity. */
import {afterEach, expect, it} from 'bun:test';
import {act, cleanup, render, screen, waitFor, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Board} from '../src/ui/board';
import {createFamilySnapshot} from './board-fixtures';

afterEach(cleanup);

/** Return the portalled visual panel that owns the accessible tooltip node. */
function tooltipPanel(tooltip: HTMLElement): HTMLElement {
  const panel = tooltip.parentElement;
  if (!panel) throw new Error('The tooltip description must sit inside its portalled panel.');
  return panel;
}

it('shows one root workflow mark with the running child and stable inspector selection', async () => {
  const user = userEvent.setup();
  const snapshot = createFamilySnapshot(1);
  const {rerender} = render(<Board connection="Connected" snapshot={snapshot} />);
  const mark = screen.getByRole('button', {name: /Root planning work; Refine; running/u});
  expect(mark.getAttribute('data-family-id')).toBe('root-0');
  expect(mark.getAttribute('data-session-id')).toBe('child-0');
  expect(mark.className).toContain('activity-running');
  expect(screen.getByText(/1 sessions · workflow stages/u)).toBeTruthy();
  await user.click(mark);
  expect(screen.getByRole('heading', {name: /Implement root work/u})).toBeTruthy();
  const updated = {
    ...snapshot,
    sessions: snapshot.sessions.map((session) =>
      session.sessionId === 'child-0'
        ? {
            ...session,
            lastEventId: session.lastEventId + 1,
            latestTurn: {userTurnId: 'next', state: 'running', error: null}
          }
        : session
    )
  };
  act(() => rerender(<Board connection="Connected" snapshot={updated} />));
  expect(
    screen.getByRole('button', {name: /Root planning work; Refine; running/u}).getAttribute('data-family-id')
  ).toBe('root-0');
  expect(
    screen
      .getByRole('button', {name: /Root planning work; Refine; running/u})
      .querySelector('[data-session-update-pulse]')
  ).not.toBeNull();
});

it('searches both tab titles and identities while counting one logical entry', async () => {
  const user = userEvent.setup();
  render(<Board connection="Connected" snapshot={createFamilySnapshot(1)} />);
  await user.type(screen.getByRole('searchbox'), 'child-0');
  expect(screen.getByRole('button', {name: /Root planning work; Refine; running/u})).toBeTruthy();
  expect(document.querySelector('.board-summary')?.textContent).toContain('1 visible sessions');
});

it('keeps a live child visible when its saved root context is removed', () => {
  const snapshot = createFamilySnapshot(1);
  const removedRoot = {
    ...snapshot,
    sessions: snapshot.sessions.map((session) =>
      session.sessionId === 'root-0' ? {...session, removed: true} : session
    )
  };
  render(<Board connection="Connected" snapshot={removedRoot} />);
  expect(screen.getByRole('button', {name: /Root planning work; Refine; running/u})).toBeTruthy();
});

it('hides an archived root family until archived entries are included', async () => {
  const user = userEvent.setup();
  const snapshot = createFamilySnapshot(1);
  const archivedRoot = {
    ...snapshot,
    sessions: snapshot.sessions.map((session) =>
      session.sessionId === 'root-0' ? {...session, archived: true} : session
    )
  };
  render(<Board connection="Connected" snapshot={archivedRoot} />);
  expect(screen.queryByRole('button', {name: /Root planning work; Refine; running/u})).toBeNull();

  await user.click(screen.getByRole('checkbox', {name: 'Include archived and removed'}));
  expect(screen.getByRole('button', {name: /Root planning work; Refine; running/u})).toBeTruthy();
  expect(document.querySelector('.board-summary')?.textContent).toContain('1 visible sessions');
});

it('keeps a selected child open when its parent link arrives later', async () => {
  const user = userEvent.setup();
  const linked = createFamilySnapshot(1);
  const unlinked = {
    ...linked,
    sessions: linked.sessions.map((session) =>
      session.sessionId === 'child-0' ? {...session, parentSessionId: null} : session
    )
  };
  const {rerender} = render(<Board connection="Connected" snapshot={unlinked} />);
  await user.click(screen.getByRole('button', {name: /Child execution; Planning; running/u}));
  expect(screen.getByRole('button', {name: 'Close session inspector'})).toBeTruthy();

  act(() => rerender(<Board connection="Connected" snapshot={linked} />));
  const rootMark = screen.getByRole('button', {name: /Root planning work; Refine; running/u});
  expect(screen.getByRole('heading', {name: /Implement root work/u})).toBeTruthy();
  expect(rootMark.getAttribute('aria-pressed')).toBe('true');

  await user.click(screen.getByRole('button', {name: 'Close session inspector'}));
  expect(document.activeElement).toBe(rootMark);
});

it('settles family recency quietly from collector-persisted snapshot updates', () => {
  const snapshot = createFamilySnapshot(1);
  const initial = {
    ...snapshot,
    collector: {...snapshot.collector, state: 'following'},
    sessions: snapshot.sessions.map((session) => ({...session, source: 'persisted' as const}))
  };
  const {rerender} = render(<Board connection="Connected" snapshot={initial} />);
  const mark = screen.getByRole('button', {name: /Root planning work; Refine; running/u});
  expect(mark.getAttribute('data-session-id')).toBe('child-0');

  const enriched = {
    ...initial,
    cursor: initial.cursor + 2,
    sessions: initial.sessions.map((session) => ({
      ...session,
      lastEventId: session.lastEventId + 2,
      recencyChecked: true,
      recencyActivityEventId: session.lastActivityEventId ?? 0,
      latestHistoryAt: session.sessionId === 'root-0' ? '2026-11-08T16:26:01.199Z' : '2026-11-03T22:05:49.972Z'
    }))
  };
  act(() => rerender(<Board connection="Connected" snapshot={enriched} />));
  expect(mark.getAttribute('data-session-id')).toBe('root-0');
  expect(mark.querySelector('[data-session-update-pulse]')).toBeNull();
});

it('marks a family inspector provisional when execution advances ahead of persisted recency', async () => {
  const user = userEvent.setup();
  const base = createFamilySnapshot(1);
  const settled = {
    ...base,
    collector: {...base.collector, state: 'following'},
    sessions: base.sessions.map((session) => ({
      ...session,
      source: 'persisted' as const,
      lastActivityEventId: 10,
      recencyChecked: true,
      recencyActivityEventId: 10,
      latestHistoryAt: session.sessionId === 'root-0' ? '2026-11-10T18:41:02.707Z' : '2026-11-03T22:05:49.972Z'
    }))
  };
  const {rerender} = render(<Board connection="Connected" snapshot={settled} />);
  const mark = screen.getByRole('button', {name: /Root planning work; Refine; idle/u});
  expect(mark.getAttribute('data-session-id')).toBe('root-0');
  await user.click(mark);
  expect(screen.queryByText(/Tab recency is pending or unavailable/u)).toBeNull();

  const advanced = {
    ...settled,
    cursor: settled.cursor + 1,
    sessions: settled.sessions.map((session) =>
      session.sessionId === 'child-0'
        ? {...session, lastEventId: session.lastEventId + 1, lastActivityEventId: 11}
        : session
    )
  };
  act(() => rerender(<Board connection="Connected" snapshot={advanced} />));
  expect(mark.getAttribute('data-session-id')).toBe('child-0');
  expect(screen.getByText(/Tab recency is pending or unavailable.*selected tab is provisional/u)).toBeTruthy();
});

it('applies collector quiet unknown-activity backfill without pulsing the tile', () => {
  const base = createFamilySnapshot(1);
  const unknown = {
    ...base,
    collector: {...base.collector, state: 'following'},
    sessions: [
      {
        ...base.sessions[0]!,
        state: 'unknown' as const,
        source: 'metadata' as const
      }
    ]
  };
  const {rerender} = render(<Board connection="Connected" snapshot={unknown} />);
  const backfilled = {
    ...unknown,
    cursor: unknown.cursor + 1,
    sessions: [
      {
        ...unknown.sessions[0]!,
        state: 'idle' as const,
        source: 'persisted' as const,
        activitySource: 'collector' as const,
        lastEventId: unknown.sessions[0]!.lastEventId + 1
      }
    ]
  };
  act(() => rerender(<Board connection="Connected" snapshot={backfilled} />));
  const mark = screen.getByRole('button', {name: /Root planning work; Refine; idle/u});
  expect(mark.querySelector('[data-session-update-pulse]')).toBeNull();
});

it('opens a tooltip without requesting recency or changing the family selection', async () => {
  const snapshot = createFamilySnapshot(1);
  const user = userEvent.setup();
  render(<Board connection="Connected" snapshot={snapshot} />);
  const mark = screen.getByRole('button', {name: /Root planning work; Refine; running/u});

  await user.hover(mark);
  const tooltip = await waitFor(() => screen.getByRole('tooltip'));

  expect(mark.getAttribute('data-session-id')).toBe('child-0');
  expect(mark.getAttribute('data-family-id')).toBe('root-0');
  // Root context names the task by its PR, branch and number; the child tab supplies runtime facts.
  const panel = within(tooltipPanel(tooltip));
  expect(panel.getByText('Implement root work')).toBeTruthy();
  expect(panel.getByText('feature/root-work')).toBeTruthy();
  expect(panel.getByText('#492')).toBeTruthy();
  expect(panel.getByText('running')).toBeTruthy();
  expect(tooltip.textContent).toContain('selected tab is provisional');
});

it('reads no live activity, recency or PR data for a synthetic demo mark', async () => {
  const snapshot = createFamilySnapshot(1);
  const demo = {
    ...snapshot,
    collector: {...snapshot.collector, state: 'demo' as const},
    sessions: snapshot.sessions.map((session) => ({...session, source: 'demo' as const}))
  };
  render(<Board connection="demo" snapshot={demo} />);
  await act(async () => {
    screen.getByRole('button', {name: /Root planning work; Refine; running/u}).focus();
  });
  const tooltip = await waitFor(() => screen.getByRole('tooltip'));

  expect(within(tooltipPanel(tooltip)).getByText('Synthetic demo record')).toBeTruthy();
});

it('keeps an open tooltip through a child-to-root recency change', async () => {
  const snapshot = createFamilySnapshot(1);
  const initial = {
    ...snapshot,
    collector: {...snapshot.collector, state: 'following'},
    sessions: snapshot.sessions.map((session) => ({...session, source: 'persisted' as const}))
  };
  const {rerender} = render(<Board connection="Connected" snapshot={initial} />);
  const mark = screen.getByRole('button', {name: /Root planning work; Refine; running/u});

  // Open on the provisional child selection before collector-persisted recency lands.
  await act(async () => {
    mark.focus();
  });
  const provisional = tooltipPanel(screen.getByRole('tooltip'));
  expect(within(provisional).getByText('running')).toBeTruthy();
  expect(screen.getByRole('tooltip').textContent).toContain('selected tab is provisional');

  const enriched = {
    ...initial,
    cursor: initial.cursor + 2,
    sessions: initial.sessions.map((session) => ({
      ...session,
      lastEventId: session.lastEventId + 2,
      recencyChecked: true,
      recencyActivityEventId: session.lastActivityEventId ?? 0,
      latestHistoryAt: session.sessionId === 'root-0' ? '2026-11-10T18:41:02.707Z' : '2026-11-03T22:05:49.972Z'
    }))
  };
  act(() => rerender(<Board connection="Connected" snapshot={enriched} />));
  await waitFor(() => expect(mark.getAttribute('data-session-id')).toBe('root-0'));

  const settled = tooltipPanel(screen.getByRole('tooltip'));
  expect(within(settled).getByText('idle')).toBeTruthy();
  expect(screen.getByRole('tooltip').textContent).not.toContain('selected tab is provisional');
  expect(mark.querySelector('[data-session-update-pulse]')).toBeNull();
  expect(mark.getAttribute('data-update-revision')).toBeNull();
});
