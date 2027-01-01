/** @file Keep browser history tied to the project on screen, whatever the case of its name. */
import {afterEach, expect, it, mock, spyOn} from 'bun:test';
import {act, cleanup, renderHook} from '@testing-library/react';
import fc from 'fast-check';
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
  return renderHook(() =>
    useNavigation({history: globalThis.history, isDemo: false, rows, sessions: [], workspace: 'ws'})
  ).result;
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

it.each([
  ['a removed project', '#team/removed/2.0.1', '#other/repo/1.1.1'],
  ['the project alone', '#other/repo', '#other/repo/1.1.1'],
  ['a bare task', '#anchor-1.1.3', '#other/repo/1.1.3'],
  ['a task in this project', '#other/repo/1.1.4', '#other/repo/1.1.4']
])('returns to the task on screen after leaving %s', async (_, hash, restored) => {
  const navigation = openAt(hash);
  act(() => navigation.current.visit('1.1.2', '1.1.1'));
  expect(globalThis.location.hash).toBe('#other/repo/1.1.2');
  await act(async () => {
    const moved = new Promise((resolve) => globalThis.addEventListener('hashchange', resolve, {once: true}));
    globalThis.history.back();
    await moved;
  });
  expect(globalThis.location.hash).toBe(restored);
  expect(navigation.current.anchor).toBe(restored.split('/')[2] ?? '');
});

/** Links that an operator could follow, with the task that each one leaves on screen. */
const links = fc.constantFrom(
  ['#', ''],
  ['#anchor-1.2.3', '1.2.3'],
  ['#other/repo', ''],
  ['#Other/Repo/1.1', '1.1'],
  ['#team/removed', ''],
  ['#team/removed/1.2.3', '']
);

it('pins the project on screen after any sequence of links and visits', () => {
  const step = fc.record({link: links, previous: fc.constantFrom('2.1', '2.2'), next: fc.constantFrom('3.1', '3.2')});
  fc.assert(
    fc.property(fc.array(step, {maxLength: 6}), (steps) => {
      const navigation = openAt('#other/repo');
      for (const {link, previous, next} of steps) {
        const [hash, shown] = link;
        globalThis.history.replaceState(null, '', hash);
        act(() => navigation.current.replaceAddressForLeave(previous));
        expect(globalThis.location.hash.toLowerCase()).toBe(`#other/repo/${shown || previous}`);
        act(() => navigation.current.visit(next, previous));
        expect(globalThis.location.hash).toBe(`#other/repo/${next}`);
        expect([navigation.current.repository, navigation.current.anchor]).toEqual(['other/repo', next]);
      }
      cleanup();
    }),
    {numRuns: 40}
  );
});

it('replaces a foreign address without pushing a new entry before a native link leaves', () => {
  globalThis.history.replaceState(null, '', '#team/removed/2.0.1');
  const history = {state: {scroll: 12}, replaceState: mock(() => {}), pushState: mock(() => {})};
  const {result} = renderHook(() => useNavigation({history, isDemo: false, rows, sessions: [], workspace: 'ws'}));
  act(() => result.current.replaceAddressForLeave('1.1.1'));
  expect(history.replaceState).toHaveBeenCalledTimes(1);
  expect(history.replaceState).toHaveBeenCalledWith(history.state, '', '#other/repo/1.1.1');
  expect(history.pushState).not.toHaveBeenCalled();
});
