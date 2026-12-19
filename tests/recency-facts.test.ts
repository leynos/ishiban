/** @file Preserve known history and consume only Python-published recency state. */
import {expect, it} from 'bun:test';
import type {Snapshot} from '../src/contracts';
import {recencyFactsFromSnapshot, settleFact, unconfirmedFact, type CacheEntry} from '../src/recency-facts';
import {createBoardSnapshot} from './board-fixtures';

it('keeps empty and dated history provisional without carrying it across executions', () => {
  const prior: CacheEntry = {
    basis: 7,
    fact: {outcome: 'available', latestHistoryAt: '2026-11-10T18:41:02.707Z'},
    expiresAt: 0
  };
  expect(unconfirmedFact(prior.fact, 'pending')).toEqual({
    outcome: 'pending',
    lastKnownHistoryAt: '2026-11-10T18:41:02.707Z'
  });
  expect(settleFact({outcome: 'unavailable'}, prior, 7)).toEqual({
    outcome: 'unavailable',
    lastKnownHistoryAt: '2026-11-10T18:41:02.707Z'
  });
  expect(settleFact({outcome: 'unavailable'}, prior, 8)).toEqual({outcome: 'unavailable'});
  expect(unconfirmedFact({outcome: 'available', latestHistoryAt: null}, 'pending')).toEqual({
    outcome: 'pending',
    lastKnownHistoryAt: null
  });
});

it('maps published recencyState without comparing raw activity watermarks', () => {
  const template = createBoardSnapshot().sessions[0];
  if (!template) throw new Error('The board fixture must include a session.');
  const snapshot: Snapshot = {
    ...createBoardSnapshot(),
    sessions: [
      {...template, sessionId: 'available', recencyState: 'available', latestHistoryAt: '2026-11-10T12:00:00Z'},
      {...template, sessionId: 'pending', recencyState: 'pending', latestHistoryAt: '2026-11-10T12:00:00Z'},
      {
        ...template,
        sessionId: 'ignored-raw-watermarks',
        latestHistoryAt: '2026-11-10T12:00:00Z',
        recencyChecked: true,
        recencyActivityEventId: 1,
        lastActivityEventId: 2
      }
    ]
  };
  const facts = recencyFactsFromSnapshot(snapshot);
  expect(facts.get('available')).toEqual({outcome: 'available', latestHistoryAt: '2026-11-10T12:00:00Z'});
  expect(facts.get('pending')).toEqual({outcome: 'pending', lastKnownHistoryAt: '2026-11-10T12:00:00Z'});
  expect(facts.get('ignored-raw-watermarks')).toEqual({
    outcome: 'pending',
    lastKnownHistoryAt: '2026-11-10T12:00:00Z'
  });
});
