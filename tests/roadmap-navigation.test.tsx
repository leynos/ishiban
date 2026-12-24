/** @file Keep browser history tied to the project that was on screen. */
import {afterEach, beforeEach, expect, it} from 'bun:test';
import {act, cleanup, renderHook} from '@testing-library/react';
import {useNavigation} from '../src/ui/gist/navigation';

const originalPage = globalThis.location.href;
const row = {
  repository: 'team/current',
  accessStatus: 'accessible' as const,
  isPrivate: false,
  openIssueCount: 0,
  graphqlRemaining: null,
  roadmapProgress: '0/2 · 0%'
};
/** Mount navigation on one address, for example a link to a removed project. */
function open(hash: string) {
  globalThis.history.replaceState(null, '', hash);
  const input = {isDemo: false, rows: [row], sessions: [], workspace: 'ws'};
  return renderHook(() => useNavigation(input)).result;
}

beforeEach(() => globalThis.localStorage.clear());
afterEach(() => {
  cleanup();
  globalThis.localStorage.clear();
  globalThis.history.replaceState(null, '', originalPage);
});

it.each([
  ['a removed project', '#team/removed/2.0.1', '#team/current/1.1.1'],
  ['the project alone', '#team/current', '#team/current/1.1.1'],
  ['a bare task', '#anchor-1.1.3', '#team/current/1.1.3'],
  ['a task in this project', '#team/current/1.1.4', '#team/current/1.1.4']
])('returns to the task on screen after leaving %s', async (_, hash, restored) => {
  const navigation = open(hash);
  act(() => navigation.current.visit('1.1.2', '1.1.1'));
  expect(globalThis.location.hash).toBe('#team/current/1.1.2');
  await act(async () => {
    const moved = new Promise((resolve) => globalThis.addEventListener('hashchange', resolve, {once: true}));
    globalThis.history.back();
    await moved;
  });
  expect(globalThis.location.hash).toBe(restored);
  expect(navigation.current.anchor).toBe(restored.split('/')[2] ?? '');
});
