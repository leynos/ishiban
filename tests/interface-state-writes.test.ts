/** @file Drive preference ordering and recovery without React, fetch or browser globals. */
import {expect, it} from 'bun:test';
import type {InterfaceState} from '../src/contracts';
import {
  InterfaceStateWrites,
  SAVE_FAILED,
  demoWrites,
  type InterfaceStateSaveStatus
} from '../src/interface-state-writes';
import {deferred} from './deferred';

const first: InterfaceState = {density: 'roomy', presentation: 'matrix'};
const last: InterfaceState = {density: 'balanced', presentation: 'list'};

/** Start the first edit and control exactly when each save settles. */
function controlledWrites() {
  const saves: InterfaceState[] = [];
  const signals: string[] = [];
  const responses = [deferred<InterfaceStateSaveStatus>(), deferred<InterfaceStateSaveStatus>()] as const;
  const queue = new InterfaceStateWrites(
    (state) => {
      const response = responses[saves.length];
      if (!response) throw new Error('Unexpected preference write');
      saves.push(state);
      return response.promise;
    },
    (signal) => signals.push(signal)
  );
  const statuses: InterfaceStateSaveStatus[] = [];
  const detach = queue.attach((status) => statuses.push(status));
  queue.enqueue(first);
  /** Release the chosen response after the queue has started its request. */
  function settle(index: 0 | 1, result: InterfaceStateSaveStatus) {
    responses[index].resolve(result);
    return responses[index].promise;
  }
  return {queue, saves, signals, settle, statuses, detach};
}

it('holds successors while detached and preserves the latest pair across failed in-flight saves', async () => {
  const {queue, saves, signals, settle, statuses, detach} = controlledWrites();
  queue.enqueue(last);
  queue.beginSnapshot();
  expect(saves).toEqual([first]);
  detach();
  await settle(0, SAVE_FAILED);
  expect(statuses).toEqual(['', 'Saving interface state…', 'Saving interface state…']);
  expect(signals).toEqual(['paused']);
  expect(saves).toEqual([first]);
  expect(queue.restore(first)).toEqual(last);
  const resumed: InterfaceStateSaveStatus[] = [];
  const stop = queue.attach((status) => resumed.push(status));
  expect(signals).toEqual(['paused', 'resumed']);
  expect(saves).toEqual([first, last]);
  await settle(1, '');
  stop();
  expect(resumed).toEqual(['Saving interface state…', '']);
  expect(signals).toEqual(['paused', 'resumed']);
  expect(queue.restore(first)).toEqual(last);
  queue.beginSnapshot();
  expect(queue.restore(first)).toEqual(first);
});

it.each(['attached', 'remounted'])('allows explicit recovery without automatic retries while %s', async (mode) => {
  const owner = controlledWrites();
  await owner.settle(0, SAVE_FAILED);
  expect(owner.statuses.at(-1)).toBe(SAVE_FAILED);
  let stop = owner.detach;
  if (mode === 'remounted') {
    owner.detach();
    owner.queue.beginSnapshot();
    expect(owner.queue.restore(last)).toEqual(first);
    stop = owner.queue.attach((status) => owner.statuses.push(status));
    expect(owner.statuses.at(-1)).toBe(SAVE_FAILED);
  }
  expect(owner.saves).toEqual([first]);
  owner.queue.enqueue(last);
  await owner.settle(1, '');
  stop();
  expect(owner.saves).toEqual([first, last]);
  expect(owner.statuses.slice(-2)).toEqual(['Saving interface state…', '']);
  expect(owner.signals).toEqual([]);
});

it('does not retain demo edits or notify a cookie writer', () => {
  const statuses: InterfaceStateSaveStatus[] = [];
  const detach = demoWrites.attach((status) => statuses.push(status));
  demoWrites.enqueue(first);
  detach();
  expect(demoWrites.restore(last)).toEqual(last);
  expect(statuses).toEqual([]);
});
