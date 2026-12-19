/** @file Verify application mode switches release the browser transport. */
import {afterEach, expect, it, spyOn} from 'bun:test';
import {act, cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {liveFeed} from '../src/client';
import {memoryFeed} from '../src/memory-feed';
import {Application, initialBoardMode} from '../src/ui/application';
import {createBoardSnapshot, firstSession, followingSnapshot} from './board-fixtures';
import {ControlledEventSource, installControlledEventSource} from './controlled-event-source';
import {deferred} from './deferred';

afterEach(cleanup);

const demo = createBoardSnapshot();
const feeds = {demo: memoryFeed(demo), live: liveFeed};

/** Exercise the inspector and preferences while the live transport is unavailable. */
async function exerciseDemo(): Promise<void> {
  const mark = await screen.findByRole('button', {name: /Synthetic planning task 01/u});
  fireEvent.click(mark);
  expect(screen.getByText('Synthetic demo session')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name: 'Matrix'}));
  await Promise.resolve();
}

it('opens an explicit demo with no snapshot, stream, preference save or inspector lookup', async () => {
  const restore = installControlledEventSource();
  const requests = spyOn(globalThis, 'fetch');
  try {
    expect(initialBoardMode('')).toBe('live');
    expect(initialBoardMode('?demo=0')).toBe('live');
    render(<Application feeds={feeds} initialMode={initialBoardMode('?demo=1')} />);
    expect(await screen.findByText('Demo preferences stay in this view.')).toBeTruthy();
    await exerciseDemo();
    expect(requests).not.toHaveBeenCalled();
    expect(ControlledEventSource.instances).toHaveLength(0);
  } finally {
    requests.mockRestore();
    restore();
  }
});

it('switches away from a live stream and opens a fresh snapshot only on return', async () => {
  const restore = installControlledEventSource();
  const requests = spyOn(globalThis, 'fetch').mockImplementation(
    Object.assign(async () => Response.json({...demo, sessions: []}), {preconnect: () => null})
  );
  try {
    render(<Application feeds={feeds} initialMode="live" />);
    await waitFor(() => expect(ControlledEventSource.instances).toHaveLength(1));
    fireEvent.click(screen.getByRole('button', {name: /Demo data/u}));
    await exerciseDemo();
    expect(ControlledEventSource.instances[0]?.closeCount).toBe(1);
    expect(requests).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', {name: /Live · leynos/u}));
    await waitFor(() => expect(ControlledEventSource.instances).toHaveLength(2));
    expect(requests).toHaveBeenCalledTimes(2);
  } finally {
    cleanup();
    requests.mockRestore();
    restore();
  }
});

it('aborts an outstanding snapshot when the user selects demo', async () => {
  let pending: AbortSignal | null | undefined;
  const requests = spyOn(globalThis, 'fetch').mockImplementation(
    Object.assign(
      async (_input: RequestInfo | URL, init?: RequestInit) => {
        pending = init?.signal;
        return new Promise<Response>((_resolve, reject) =>
          pending?.addEventListener('abort', () => reject(new Error('Cancelled')), {once: true})
        );
      },
      {preconnect: () => null}
    )
  );
  try {
    render(<Application feeds={feeds} initialMode="live" />);
    await waitFor(() => expect(pending?.aborted).toBe(false));
    fireEvent.click(screen.getByRole('button', {name: /Demo data/u}));
    await exerciseDemo();
    expect(pending?.aborted).toBe(true);
    expect(requests).toHaveBeenCalledTimes(1);
  } finally {
    requests.mockRestore();
  }
});

it.each(['demo', 'live'] as const)('orders pending live writes when the first settles in %s', async (settleIn) => {
  const first = deferred<Response>();
  const second = deferred<Response>();
  const writes: string[] = [];
  const requests = spyOn(globalThis, 'fetch').mockImplementation(
    Object.assign(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        expect(input).toBe('/api/v1/interface-state');
        writes.push(String(init?.body));
        if (writes.length === 1) return first.promise;
        if (writes.length === 2) return second.promise;
        return new Response(null, {status: 204});
      },
      {preconnect: () => null}
    )
  );
  const releaseFirst = async (): Promise<void> => {
    await act(async () => {
      first.resolve(new Response(null, {status: 204}));
      await first.promise;
    });
  };
  try {
    render(<Application feeds={{...feeds, live: memoryFeed(followingSnapshot([]))}} initialMode="live" />);
    const density = await screen.findByRole('combobox', {name: 'Mark density'});
    fireEvent.change(density, {target: {value: 'roomy'}});
    await waitFor(() => expect(writes).toHaveLength(1));
    fireEvent.click(screen.getByRole('button', {name: 'Matrix'}));
    fireEvent.click(screen.getByRole('button', {name: /Demo data/u}));
    await exerciseDemo();
    if (settleIn === 'demo') await releaseFirst();
    expect(writes).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', {name: /Live · leynos/u}));
    await screen.findByRole('button', {name: 'List'});
    fireEvent.click(screen.getByRole('button', {name: 'List'}));
    await act(() => Promise.resolve());
    if (settleIn === 'live') {
      expect(writes).toHaveLength(1);
      await releaseFirst();
    }
    await waitFor(() => expect(writes).toHaveLength(2));
    second.resolve(new Response(null, {status: 204}));
    await waitFor(() => expect(writes).toHaveLength(3));
    expect(writes.map((body) => JSON.parse(body))).toEqual([
      {density: 'roomy', presentation: 'panorama'},
      {density: 'roomy', presentation: 'matrix'},
      {density: 'roomy', presentation: 'list'}
    ]);
    await waitFor(() => expect(screen.queryByText('Saving interface state…')).toBeNull());
  } finally {
    cleanup();
    first.resolve(new Response(null, {status: 204}));
    second.resolve(new Response(null, {status: 204}));
    await act(() => Promise.resolve());
    requests.mockRestore();
  }
});

/** Control the live save and returning snapshot independently, with one optional retry. */
function mockPreferenceSnapshots(retry: boolean) {
  const save = deferred<Response>();
  const next = deferred<Response>();
  let reads = 0;
  const requests = spyOn(globalThis, 'fetch').mockImplementation(
    Object.assign(
      async (input: RequestInfo | URL) => {
        if (input === '/api/v1/interface-state') return save.promise;
        reads += 1;
        if (retry && reads === 2) return new Response(null, {status: 503});
        return reads === 1 ? Response.json({...followingSnapshot([])}) : next.promise;
      },
      {preconnect: () => null}
    )
  );
  const finish = async () => {
    await act(async () => {
      save.resolve(new Response(null, {status: 204}));
      await save.promise;
    });
  };
  return {requests, next, finish, readCount: () => reads};
}

it.each([
  ['before', false, 'balanced'],
  ['in flight', false, 'roomy'],
  ['between attempts', true, 'balanced'],
  ['in flight', true, 'roomy']
] as const)('restores cookie changes by save timing (%s, retry=%s)', async (timing, retry, expectedDensity) => {
  const restore = installControlledEventSource();
  const {requests, next, finish, readCount} = mockPreferenceSnapshots(retry);
  try {
    render(<Application feeds={feeds} initialMode="live" />);
    const density = await screen.findByRole('combobox', {name: 'Mark density'});
    fireEvent.change(density, {target: {value: 'roomy'}});
    if (timing === 'before') await finish();
    fireEvent.click(screen.getByRole('button', {name: /Demo data/u}));
    await screen.findByRole('button', {name: /Synthetic planning task 01/u});
    fireEvent.click(screen.getByRole('button', {name: /Live · leynos/u}));
    await waitFor(() => expect(readCount()).toBe(2));
    if (retry) {
      await screen.findByText('Reconnecting');
      if (timing === 'between attempts') await finish();
      await waitFor(() => expect(readCount()).toBe(3), {timeout: 3500});
    }
    if (timing === 'in flight') await finish();
    next.resolve(
      Response.json({...followingSnapshot([]), interfaceState: {density: 'balanced', presentation: 'matrix'}})
    );
    await waitFor(() => expect(ControlledEventSource.instances).toHaveLength(2));
    const restored = await screen.findByRole<HTMLSelectElement>('combobox', {name: 'Mark density'});
    expect(restored.value).toBe(expectedDensity);
  } finally {
    cleanup();
    requests.mockRestore();
    restore();
  }
});

/** Hold both inspector reads and the submitted write across a board switch. */
function holdInspectorRequests(stage: 'refresh' | 'details') {
  const reads = new Map<string, AbortSignal>();
  const save = deferred<Response>();
  const pending = deferred<Response>();
  const requests = spyOn(globalThis, 'fetch').mockImplementation(
    Object.assign(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === 'PUT') return save.promise;
        if (init?.method === 'POST' && stage === 'details') return new Response(null, {status: 503});
        if (init?.signal) reads.set(String(input), init.signal);
        return pending.promise;
      },
      {preconnect: () => null}
    )
  );
  return {requests, reads, save, pending};
}

/** Reuse the demo identity so a leaked live acknowledgement would change the selected mark. */
function liveInspectorFixture() {
  const session = firstSession(demo);
  const live = followingSnapshot([
    {
      ...session,
      source: 'persisted',
      title: 'Live task',
      pullRequests: [{url: 'https://github.com/example/project/pull/123', title: null, status: 'merged'}]
    }
  ]);
  const query = new URLSearchParams({
    sessionId: session.sessionId,
    workspaceId: live.workspaceId,
    lastEventId: String(session.lastEventId)
  });
  return {session, live, query};
}

/** Check both lookup lifetimes independently of whether the transport honours cancellation. */
function expectInspectorSignals(reads: ReadonlyMap<string, AbortSignal>, query: URLSearchParams, aborted: boolean) {
  for (const route of ['session-agent', 'session-pull-requests']) {
    expect(reads.get(`/api/v1/${route}?${query}`)?.aborted).toBe(aborted);
  }
}

it.each([
  'refresh',
  'details'
] as const)('abandons inspector %s but lets a live annotation settle in demo', async (stage) => {
  const {session, live, query} = liveInspectorFixture();
  const {requests, reads, save, pending} = holdInspectorRequests(stage);
  try {
    render(<Application feeds={{...feeds, live: memoryFeed(live)}} initialMode="live" />);
    fireEvent.click(await screen.findByRole('button', {name: /Live task/u}));
    await waitFor(() => expect(reads.size).toBe(2));
    expectInspectorSignals(reads, query, false);
    fireEvent.change(screen.getByLabelText('Status'), {target: {value: 'blocked'}});
    const write = requests.mock.calls.find(([, init]) => init?.method === 'PUT');
    if (!write) throw new Error('Expected a pending annotation save.');
    expect(write[0]).toBe('/api/v1/task-annotations');
    const count = requests.mock.calls.length;
    fireEvent.click(screen.getByRole('button', {name: /Demo data/u}));
    fireEvent.click(await screen.findByRole('button', {name: /Synthetic planning task 01/u}));
    expectInspectorSignals(reads, query, true);
    expect(write[1]?.signal?.aborted).not.toBe(true);
    const annotation = {status: 'blocked', note: 'Live only', updatedAt: '2026-12-09T20:00:00Z'};
    const response = Response.json({workspaceId: live.workspaceId, taskId: session.sessionId, annotation, revision: 1});
    await act(async () => {
      pending.resolve(new Response(null, {status: 503}));
      save.resolve(response);
      await save.promise;
    });
    expect(response.bodyUsed).toBe(true);
    expect(requests).toHaveBeenCalledTimes(count);
    expect(screen.getByText('Synthetic demo session')).toBeTruthy();
    expect(screen.getByLabelText<HTMLTextAreaElement>('Note').value).toBe('');
    expect(
      screen.getByRole('button', {name: /Synthetic planning task 01/u}).getAttribute('data-task-status')
    ).toBeNull();
  } finally {
    cleanup();
    requests.mockRestore();
  }
});
