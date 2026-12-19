/** @file Fill missing terminal PR titles without replacing newer source metadata. */
import {afterEach, expect, it, spyOn} from 'bun:test';
import {act, cleanup, renderHook, waitFor} from '@testing-library/react';
import type {Session} from '../src/contracts';
import type {PrStackFacts} from '../src/ui/pr-stack-order';
import {usePullRequestTitles} from '../src/ui/pull-request-titles';
import {firstSession, createBoardSnapshot} from './board-fixtures';
import {deferred} from './deferred';

afterEach(cleanup);

interface DetailOverrides {
  readonly workspaceId?: string;
  readonly sessionId?: string;
  readonly lastEventId?: number;
  readonly titles?: Readonly<Record<string, string>>;
  readonly stack?: Readonly<Record<string, PrStackFacts>>;
}

/** Keep each test's associations while sharing the live-session boundary. */
function persistedSession(pullRequests: Session['pullRequests']): Session {
  return {...firstSession(createBoardSnapshot()), source: 'persisted', pullRequests};
}

/** Build a scoped PR response while allowing one deliberately foreign fact. */
function detailResponse(session: Session, overrides: DetailOverrides): Response {
  return Response.json({
    workspaceId: 'workspace-1',
    sessionId: session.sessionId,
    lastEventId: session.lastEventId,
    titles: {},
    stack: {},
    ...overrides
  });
}

/** Build the explicit refresh response for one detail response's identity. */
async function refreshResponse(detail: Response): Promise<Response> {
  // SAFETY: the fixture body is JSON; the identity fields stay unknown.
  const body = (await detail.clone().json()) as {
    workspaceId?: unknown;
    sessionId?: unknown;
    lastEventId?: unknown;
  };
  return Response.json({
    workspaceId: body.workspaceId,
    sessionId: body.sessionId,
    lastEventId: body.lastEventId,
    refresh: {isPartial: false, failure: null, defaults: 'ok'}
  });
}

/** Install method-aware responses for the explicit refresh and read-only query. */
function mockDetailResponse(makeResponse: () => Response) {
  const fetchFixture = Object.assign(
    async (_input: RequestInfo | URL, init?: RequestInit) => {
      const detail = makeResponse();
      return init?.method === 'POST' ? refreshResponse(detail) : detail;
    },
    {preconnect: () => null}
  );
  return spyOn(globalThis, 'fetch').mockImplementation(fetchFixture);
}

/** Render a selected source session under the real hook. */
function renderSelectedSession(session: Session) {
  return renderHook(({selected}) => usePullRequestTitles(selected, 'workspace-1'), {
    initialProps: {selected: session}
  });
}

/** Capture lookup deadlines while retaining real timers for React polling. */
function captureLookupTimers() {
  const realSetTimeout = globalThis.setTimeout;
  const scheduled: {callback: () => void; delay: number}[] = [];
  // SAFETY: this fixture uses the callback-and-delay overload; the spy forwards
  // those arguments to the captured timer and returns its original handle.
  const timeoutSpy = spyOn(globalThis, 'setTimeout').mockImplementation(((callback: () => void, delay?: number) => {
    if (delay !== undefined && delay >= 1000) scheduled.push({callback, delay});
    return realSetTimeout(callback, delay);
  }) as typeof setTimeout);
  return {scheduled, timeoutSpy};
}

/** Hold POST until its signal aborts, then return a cached title on GET. */
function mockTimedOutRefresh(session: Session, url: string) {
  const getStarted = Promise.withResolvers<void>();
  const fixture = mockTitleRequests(async (init) => {
    if (init.method === 'POST') {
      return new Promise<Response>((_resolve, reject) => {
        init.signal?.addEventListener('abort', () => reject(new DOMException('Refresh timed out', 'AbortError')), {
          once: true
        });
      });
    }
    getStarted.resolve();
    if (init.signal?.aborted) throw new DOMException('Fallback was cancelled', 'AbortError');
    return detailResponse(session, {titles: {[url]: 'Cached PR title'}});
  });
  return {...fixture, getStarted: getStarted.promise};
}

/** Record both title requests while supplying one test-specific response. */
function mockTitleRequests(read: (init: RequestInit, input: RequestInfo | URL) => Promise<Response>) {
  const requests: RequestInit[] = [];
  const fetchFixture = Object.assign(
    async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      requests.push(init ?? {});
      return read(init ?? {}, input);
    },
    {preconnect: () => null}
  );
  return {requests, fetchSpy: spyOn(globalThis, 'fetch').mockImplementation(fetchFixture)};
}

/** Own fetch-mock cleanup around one hook assertion sequence. */
async function withSelectedSession(
  session: Session,
  response: Response,
  verify: (
    evidence: ReturnType<typeof renderSelectedSession> & {
      fetchSpy: ReturnType<typeof mockDetailResponse>;
      parsedBodies: readonly unknown[];
    }
  ) => Promise<void>
): Promise<void> {
  const parsedBodies: unknown[] = [];
  const fetchSpy = mockDetailResponse(() => {
    const freshResponse = response.clone();
    const readJson = freshResponse.json.bind(freshResponse);
    freshResponse.json = async () => {
      const body: unknown = await readJson();
      parsedBodies.push(body);
      return body;
    };
    return freshResponse;
  });
  try {
    await verify({...renderSelectedSession(session), fetchSpy, parsedBodies});
  } finally {
    fetchSpy.mockRestore();
  }
}

it('resolves a merged PR name lazily while retaining the session title and stage', async () => {
  const url = 'https://github.com/example/project/pull/123';
  const session: Session = {
    ...persistedSession([{url, title: null, status: 'merged'}]),
    stage: 'merged' as const
  };
  await withSelectedSession(
    session,
    detailResponse(session, {titles: {[url]: 'A merged pull request'}}),
    async ({result, rerender, fetchSpy}) => {
      await waitFor(() => expect(result.current.pullRequests[0]?.title).toBe('A merged pull request'));
      expect(result.current.title).toBe(session.title);
      expect(result.current.stage).toBe('merged');
      const path = `/api/v1/session-pull-requests?sessionId=${session.sessionId}&workspaceId=workspace-1&lastEventId=${session.lastEventId}`;
      expect(fetchSpy.mock.calls.map(([input, init]) => [init?.method, input])).toEqual([
        ['POST', path],
        ['GET', path]
      ]);
      rerender({selected: {...session, pullRequests: [{url, title: 'Newer catalogue title', status: 'merged'}]}});
      expect(result.current.pullRequests[0]?.title).toBe('Newer catalogue title');
    }
  );
});

it('keeps a fresh fallback GET budget after the refresh deadline', async () => {
  const url = 'https://github.com/example/project/pull/123';
  const session = persistedSession([{url, title: null, status: 'merged'}]);
  const {scheduled, timeoutSpy} = captureLookupTimers();
  const {requests, fetchSpy, getStarted} = mockTimedOutRefresh(session, url);
  try {
    renderSelectedSession(session);
    const refreshTimer = scheduled.find(({delay}) => delay < 45_000);
    expect(refreshTimer).toBeDefined();
    refreshTimer?.callback();
    await getStarted;
    expect(requests).toHaveLength(2);
    expect(requests[1]?.signal?.aborted).toBe(false);
  } finally {
    cleanup();
    fetchSpy.mockRestore();
    timeoutSpy.mockRestore();
  }
});

it('cancels both refresh and fallback signals when the inspector closes', async () => {
  const url = 'https://github.com/example/project/pull/123';
  const session = persistedSession([{url, title: null, status: 'merged'}]);
  const {requests, fetchSpy} = mockTitleRequests(async (init) => {
    if (init.method === 'POST') throw new Error('Refresh unavailable');
    return new Promise<Response>(() => {});
  });
  try {
    const {unmount} = renderSelectedSession(session);
    await waitFor(() => expect(requests).toHaveLength(2));
    unmount();
    expect(requests[0]?.signal?.aborted).toBe(true);
    expect(requests[1]?.signal?.aborted).toBe(true);
  } finally {
    fetchSpy.mockRestore();
  }
});

it.each([
  ['foreign workspace', 'another-workspace', true],
  ['foreign session', 'workspace-1', false]
])('ignores a %s PR-title response after it is processed', async (_case, responseWorkspaceId, isMatchingSession) => {
  const url = 'https://github.com/example/project/pull/123';
  const session = persistedSession([{url, title: null, status: 'merged'}]);
  const response = detailResponse(session, {
    workspaceId: responseWorkspaceId,
    sessionId: isMatchingSession ? session.sessionId : 'another-session',
    titles: {[url]: 'Foreign pull request title'}
  });
  const originalJson = response.json.bind(response);
  const jsonFinished = Promise.withResolvers<void>();
  response.json = async () => {
    const body: unknown = await originalJson();
    jsonFinished.resolve();
    return body;
  };
  const fetchSpy = mockDetailResponse(() => response);
  try {
    const {result} = renderHook(() => usePullRequestTitles(session, 'workspace-1'));
    await act(async () => {
      await jsonFinished.promise;
      // Let the lookup settle and React apply any queued title update.
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(result.current.pullRequests[0]?.title).toBeNull();
    expect(result.current.title).toBe(session.title);
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  } finally {
    fetchSpy.mockRestore();
  }
});

it('fetches stack facts for two already titled PRs and ignores a stale revision', async () => {
  const lower = 'https://github.com/leynos/axinite/pull/740';
  const upper = 'https://github.com/leynos/axinite/pull/364';
  const session = persistedSession([
    {url: lower, title: 'Prerequisite', status: 'merged'},
    {url: upper, title: 'Dependent (#333)', status: 'open'}
  ]);
  const stack = {
    [upper]: {
      baseRefName: 'prerequisite',
      headRefName: 'dependent',
      isCrossRepository: false,
      mergedAt: null
    }
  };
  await withSelectedSession(
    session,
    detailResponse(session, {stack}),
    async ({result, rerender, fetchSpy, parsedBodies}) => {
      await waitFor(() => expect(result.current.inspectorStack?.[upper]?.baseRefName).toBe('prerequisite'));
      rerender({selected: {...session, lastEventId: session.lastEventId + 1}});
      await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(4));
      const revisions = fetchSpy.mock.calls.map(([input]) =>
        new URL(String(input), 'http://localhost').searchParams.get('lastEventId')
      );
      const prior = String(session.lastEventId);
      const next = String(session.lastEventId + 1);
      expect(revisions).toEqual([prior, prior, next, next]);
      await waitFor(() => expect(parsedBodies).toHaveLength(2));
      expect(parsedBodies[1]).toMatchObject({lastEventId: session.lastEventId});
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(result.current.inspectorStack).toBeUndefined();
    }
  );
});

/** Hold the previous session's GET while serving the same PR for the new selection. */
function mockSelectionChange(previous: Session, current: Session, url: string) {
  const details = (session: Session, label: string) =>
    detailResponse(session, {
      titles: {[url]: label},
      stack: {[url]: {baseRefName: label, headRefName: 'feature', isCrossRepository: false, mergedAt: null}}
    });
  const late = deferred<Response>();
  const oldResponse = details(previous, 'Previous');
  const newResponse = details(current, 'Current');
  const fixture = mockTitleRequests(async (init, input) => {
    const isPrevious = new URL(String(input), 'http://localhost').searchParams.get('sessionId') === previous.sessionId;
    if (init.method === 'POST') return refreshResponse(isPrevious ? oldResponse : newResponse);
    return isPrevious ? late.promise : newResponse;
  });
  return {...fixture, late, oldResponse};
}

it('keeps the new selection’s title and stack when the previous GET ignores cancellation', async () => {
  const url = 'https://github.com/example/project/pull/123';
  const previous = persistedSession([{url, title: null, status: 'open'}]);
  const current = {...previous, sessionId: 'new-selection'};
  const {requests, fetchSpy, late, oldResponse} = mockSelectionChange(previous, current, url);
  try {
    const {result, rerender} = renderSelectedSession(previous);
    await waitFor(() => expect(requests).toHaveLength(2));
    rerender({selected: current});
    expect(requests[1]?.signal?.aborted).toBe(true);
    await waitFor(() => expect(result.current.pullRequests[0]?.title).toBe('Current'));
    await act(async () => {
      late.resolve(oldResponse);
      await late.promise;
    });
    expect(oldResponse.bodyUsed).toBe(true);
    expect(result.current.pullRequests[0]?.title).toBe('Current');
    expect(result.current.inspectorStack?.[url]?.baseRefName).toBe('Current');
  } finally {
    fetchSpy.mockRestore();
  }
});

it('does not fetch PR titles for synthetic demo data', () => {
  const session = {
    ...firstSession(createBoardSnapshot()),
    pullRequests: [{url: 'https://github.com/example/project/pull/123', title: null, status: 'merged'}]
  };
  const fetchSpy = spyOn(globalThis, 'fetch');
  try {
    const {result} = renderHook(() => usePullRequestTitles(session, 'demo'));
    expect(result.current).toBe(session);
    expect(fetchSpy).not.toHaveBeenCalled();
  } finally {
    fetchSpy.mockRestore();
  }
});

it('skips the detail query when a pending refresh rejects after unmount', async () => {
  const url = 'https://github.com/example/project/pull/123';
  const session = persistedSession([{url, title: null, status: 'merged'}]);
  const refresh = Promise.withResolvers<Response>();
  const fallback = Promise.withResolvers<Response>();
  const {requests, fetchSpy} = mockTitleRequests((init) =>
    init.method === 'POST' ? refresh.promise : fallback.promise
  );
  try {
    const {result, unmount} = renderSelectedSession(session);
    expect(requests.map(({method}) => method)).toEqual(['POST']);
    expect(requests[0]?.signal?.aborted).toBe(false);
    unmount();
    expect(requests[0]?.signal?.aborted).toBe(true);
    await act(async () => {
      refresh.reject(new DOMException('Inspector closed', 'AbortError'));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(requests.map(({method}) => method)).toEqual(['POST']);
    expect(result.current).toBe(session);
  } finally {
    fetchSpy.mockRestore();
  }
});
