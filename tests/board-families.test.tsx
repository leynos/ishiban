/** @file Verify one stable board mark combines root workflow and latest-tab activity. */
import {afterEach, expect, it, setSystemTime} from 'bun:test';
import {act, cleanup, render, screen, waitFor, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Board} from '../src/ui/board';
import {createFamilySnapshot} from './board-fixtures';
import {installFamilyBrowser} from './family-browser-fixture';
import {deferred, type Deferred} from './deferred';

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

it('settles visible family recency quietly from two validated history frames', async () => {
  const snapshot = createFamilySnapshot(1);
  const live = {
    ...snapshot,
    collector: {...snapshot.collector, state: 'running'},
    sessions: snapshot.sessions.map((session) => ({...session, source: 'persisted' as const}))
  };
  const requested: string[][] = [];
  const fetchRecency = async (_input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const body = JSON.parse(String(init?.body));
    requested.push(body.sessionIds);
    const lines = live.sessions.map((session) => ({
      workspaceId: live.workspaceId,
      sessionId: session.sessionId,
      lastActivityEventId: session.lastActivityEventId ?? 0,
      outcome: 'available',
      latestHistoryAt: session.sessionId === 'root-0' ? '2026-11-08T16:26:01.199Z' : '2026-11-03T22:05:49.972Z'
    }));
    return new Response(`${lines.map((line) => JSON.stringify(line)).join('\n')}\n`);
  };
  const browser = installFamilyBrowser(fetchRecency);
  try {
    render(<Board connection="Connected" snapshot={live} />);
    const mark = screen.getByRole('button', {name: /Root planning work; Refine; running/u});
    act(() => browser.visibility(mark, true));
    await waitFor(() => expect(mark.getAttribute('data-session-id')).toBe('root-0'));
    expect(requested).toEqual([['child-0', 'root-0']]);
    expect(mark.querySelector('[data-session-update-pulse]')).toBeNull();
  } finally {
    browser.restore();
  }
});

it('marks a hidden-family inspector provisional when its settled history expires', async () => {
  let now = Date.now();
  setSystemTime(now);
  const snapshot = createFamilySnapshot(1);
  const requests: Deferred<Response>[] = [];
  const browser = installFamilyBrowser(async (input) => {
    if (String(input) !== '/api/v1/sessions/recency') return new Response('', {status: 404});
    const request = deferred<Response>();
    requests.push(request);
    return request.promise;
  });
  try {
    const user = userEvent.setup();
    const {rerender} = render(<Board connection="Connected" snapshot={snapshot} />);
    const mark = screen.getByRole('button', {name: /Root planning work; Refine; running/u});
    act(() => browser.visibility(mark, true));
    await waitFor(() => expect(requests.length).toBe(1));
    const frames = snapshot.sessions.map((session) =>
      JSON.stringify({
        workspaceId: snapshot.workspaceId,
        sessionId: session.sessionId,
        lastActivityEventId: session.lastActivityEventId ?? 0,
        outcome: 'available',
        latestHistoryAt: session.sessionId === 'root-0' ? '2026-11-10T18:41:02.707Z' : '2026-11-03T22:05:49.972Z'
      })
    );
    await act(async () => requests[0]?.resolve(new Response(`${frames.join('\n')}\n`)));
    await waitFor(() => expect(mark.getAttribute('data-session-id')).toBe('root-0'));
    await user.click(mark);
    expect(screen.queryByText(/Tab recency is pending or unavailable/u)).toBeNull();

    act(() => browser.visibility(mark, false));
    now += 300_001;
    setSystemTime(now);
    rerender(<Board connection="Connected" snapshot={{...snapshot}} />);
    await waitFor(() => expect(mark.getAttribute('data-session-id')).toBe('child-0'));
    expect(requests).toHaveLength(1);
    expect(screen.getByText(/Tab recency is pending or unavailable.*selected tab is provisional/u)).toBeTruthy();
  } finally {
    setSystemTime();
    browser.restore();
  }
});

it('opens a tooltip without requesting recency or changing the family selection', async () => {
  const snapshot = createFamilySnapshot(1);
  const requested: string[][] = [];
  const browser = installFamilyBrowser(async (_input, init) => {
    requested.push(JSON.parse(String(init?.body)).sessionIds);
    return new Response('');
  });
  try {
    const user = userEvent.setup();
    render(<Board connection="Connected" snapshot={snapshot} />);
    const mark = screen.getByRole('button', {name: /Root planning work; Refine; running/u});

    await user.hover(mark);
    const tooltip = await waitFor(() => screen.getByRole('tooltip'));

    expect(requested).toEqual([]);
    expect(mark.getAttribute('data-session-id')).toBe('child-0');
    expect(mark.getAttribute('data-family-id')).toBe('root-0');
    // Root context names the task while the selected child tab supplies runtime facts.
    expect(screen.getByText('Root planning work')).toBeTruthy();
    expect(within(tooltipPanel(tooltip)).getByText('running')).toBeTruthy();
    expect(tooltip.textContent).toContain('selected tab is provisional');
  } finally {
    browser.restore();
  }
});

it('reads no live activity, recency or PR data for a synthetic demo mark', async () => {
  const snapshot = createFamilySnapshot(1);
  // Synthetic demo families are excluded from every live lookup.
  const demo = {
    ...snapshot,
    collector: {...snapshot.collector, state: 'demo' as const},
    sessions: snapshot.sessions.map((session) => ({...session, source: 'demo' as const}))
  };
  const requested: string[] = [];
  const browser = installFamilyBrowser(async (input) => {
    requested.push(String(input));
    return new Response('', {status: 500});
  });
  try {
    render(<Board connection="demo" snapshot={demo} />);
    await act(async () => {
      screen.getByRole('button', {name: /Root planning work; Refine; running/u}).focus();
    });
    const tooltip = await waitFor(() => screen.getByRole('tooltip'));

    expect(requested).toEqual([]);
    expect(within(tooltipPanel(tooltip)).getByText('Synthetic demo record')).toBeTruthy();
  } finally {
    browser.restore();
  }
});

it('keeps an open tooltip through a child-to-root recency change', async () => {
  let now = Date.now();
  setSystemTime(now);
  const snapshot = createFamilySnapshot(1);
  const requests: Deferred<Response>[] = [];
  const browser = installFamilyBrowser(async (input) => {
    if (String(input) !== '/api/v1/sessions/recency') return new Response('', {status: 404});
    const request = deferred<Response>();
    requests.push(request);
    return request.promise;
  });
  try {
    const {rerender} = render(<Board connection="Connected" snapshot={snapshot} />);
    const mark = screen.getByRole('button', {name: /Root planning work; Refine; running/u});
    act(() => browser.visibility(mark, true));
    await waitFor(() => expect(requests.length).toBe(1));
    const frames = snapshot.sessions.map((session) =>
      JSON.stringify({
        workspaceId: snapshot.workspaceId,
        sessionId: session.sessionId,
        lastActivityEventId: session.lastActivityEventId ?? 0,
        outcome: 'available',
        latestHistoryAt: session.sessionId === 'root-0' ? '2026-11-10T18:41:02.707Z' : '2026-11-03T22:05:49.972Z'
      })
    );
    await act(async () => requests[0]?.resolve(new Response(`${frames.join('\n')}\n`)));
    await waitFor(() => expect(mark.getAttribute('data-session-id')).toBe('root-0'));

    await act(async () => {
      mark.focus();
    });
    const settled = tooltipPanel(screen.getByRole('tooltip'));
    expect(within(settled).getByText('idle')).toBeTruthy();

    act(() => browser.visibility(mark, false));
    now += 300_001;
    setSystemTime(now);
    rerender(<Board connection="Connected" snapshot={{...snapshot}} />);
    await waitFor(() => expect(mark.getAttribute('data-session-id')).toBe('child-0'));

    const tooltip = screen.getByRole('tooltip');
    expect(tooltip).toBeTruthy();
    expect(within(tooltipPanel(tooltip)).getByText('running')).toBeTruthy();
    expect(tooltip.textContent).toContain('selected tab is provisional');
    expect(mark.querySelector('[data-session-update-pulse]')).toBeNull();
    expect(mark.getAttribute('data-update-revision')).toBeNull();
  } finally {
    setSystemTime();
    browser.restore();
  }
});
