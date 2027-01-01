/** @file Match roadmap fragments to repositories without regard to GitHub's letter case. */
import {afterEach, expect, it, spyOn} from 'bun:test';
import {act, cleanup, renderHook} from '@testing-library/react';
import {useNavigation} from '../src/ui/gist/navigation';

type Row = Parameters<typeof useNavigation>[0]['rows'][number];

afterEach(() => {
  cleanup();
  globalThis.localStorage.clear();
  globalThis.history.replaceState(null, '', '/');
});

/** Build an accessible repository row with a cached structured roadmap unless told otherwise. */
function row(repository: string, roadmapProgress = '1/2 (50%)'): Row {
  return {
    repository,
    accessStatus: 'accessible',
    roadmapProgress,
    isPrivate: false,
    openIssueCount: 0,
    graphqlRemaining: null
  };
}

const rows = [row('other/repo', '3/4 (75%)'), row('acme/tools')];

/** Open the page at a fragment and return the hook's live result. */
function openAt(hash: string) {
  globalThis.history.replaceState(null, '', hash);
  return renderHook(() => useNavigation({isDemo: false, rows, sessions: [], workspace: 'ws'})).result;
}

it.each([
  ['#Acme/Tools/1.2.3', 'acme/tools', '1.2.3'],
  ['#Acme/Tools', 'acme/tools', ''],
  ['#Foreign/Repo/1.2.3', 'other/repo', '']
])('reads %s by repository identity, not spelling', (hash, repository, anchor) => {
  const {current} = openAt(hash);
  expect([current.repository, current.anchor]).toEqual([repository, anchor]);
});

it('adds no history entry for another spelling of the same place', () => {
  const result = openAt('#Acme/Tools/1.2');
  const push = spyOn(globalThis.history, 'pushState');
  act(() => result.current.visit('1.2', ''));
  act(() => result.current.setChoice('ACME/Tools'));
  const pushes = push.mock.calls.length;
  push.mockRestore();
  expect(pushes).toBe(0);
  expect([result.current.repository, result.current.anchor]).toEqual(['acme/tools', '1.2']);
});
