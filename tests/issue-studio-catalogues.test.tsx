/** @file Check that the browser follows a deferred Lody refresh without repeating it. */
import {expect, it, mock} from 'bun:test';
import {act, fireEvent, render, renderHook, screen, waitFor} from '@testing-library/react';
import {useCatalogues} from '../src/ui/issue-studio/use-catalogues';
import type {Catalogue} from '../src/studio-contracts';
import {catalogueFrame, installStudioFetchMock, resetStudioAfterEach} from './issue-studio-support';
import {StudioPage} from './studio-page';

resetStudioAfterEach();
const ROUTE = '/api/v1/studio/lody-catalogues';

/** Describe a refresh that has some components left. */
function pending(completed: number): Partial<Catalogue> {
  return {
    machines: [],
    errorCategory: 'deferred',
    freshness: 'stale',
    syncedAt: null,
    refresh: {completed, total: 5, retryAfterSeconds: 0.01}
  };
}

/** Answer reads in order, repeating the last answer. */
function answerInOrder(answers: readonly (() => Response)[]) {
  let index = 0;
  const spy = mock(async (_input: RequestInfo | URL) => {
    const answer = answers[Math.min(index, answers.length - 1)];
    index += 1;
    return answer ? answer() : new Response(null, {status: 503});
  });
  globalThis.fetch = Object.assign(spy, {preconnect: () => null});
  return spy;
}

it('asks for a refresh once, then follows it to the finished snapshot', async () => {
  const spy = answerInOrder([
    () => catalogueFrame(pending(1)),
    () => catalogueFrame(pending(3)),
    () => catalogueFrame()
  ]);
  const view = renderHook(() => useCatalogues({requests: 1, isRefresh: true}));
  await waitFor(() => expect(view.result.current.data?.machines).toHaveLength(1));
  expect(spy.mock.calls.map(([input]) => String(input))).toEqual([`${ROUTE}?refresh=1`, ROUTE, ROUTE]);
  await act(() => Bun.sleep(30));
  expect(spy).toHaveBeenCalledTimes(3);
});

it('keeps the last frame when a later read fails, and stops', async () => {
  const spy = answerInOrder([() => catalogueFrame(pending(2)), () => new Response(null, {status: 503})]);
  const view = renderHook(() => useCatalogues({requests: 1, isRefresh: false}));
  await waitFor(() => expect(view.result.current.failed).toBe(true));
  expect(view.result.current.data?.refresh?.completed).toBe(2);
  await act(() => Bun.sleep(30));
  expect(spy).toHaveBeenCalledTimes(2);
});

it('stops following when the page leaves', async () => {
  const spy = answerInOrder([() => catalogueFrame(pending(1))]);
  const view = renderHook(() => useCatalogues({requests: 1, isRefresh: false}));
  await waitFor(() => expect(view.result.current.data).toBeDefined());
  view.unmount();
  const reads = spy.mock.calls.length;
  await Bun.sleep(30);
  expect(spy).toHaveBeenCalledTimes(reads);
});

it('shows progress while issues stay usable', async () => {
  installStudioFetchMock({
    routes: {[ROUTE]: () => catalogueFrame({...pending(2), refresh: {completed: 2, total: 5, retryAfterSeconds: 60}})}
  });
  render(<StudioPage isDemo={false} />);
  fireEvent.focus(await screen.findByLabelText('Machine'));
  await screen.findByText(/Reading Lody choices · 2 of 5/);
  expect(await screen.findByLabelText<HTMLTextAreaElement>('Composed prompt')).toBeDefined();
});
