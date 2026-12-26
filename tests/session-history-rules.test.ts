/** @file Check which turn and which notice belong to a conversation. */
import {expect, it} from 'bun:test';
import type {Session} from '../src/contracts';
import {createDemoSnapshot} from '../src/demo';
import {historyNotice, matchingTurn} from '../src/ui/session-viewer/history-rules';

const sample = createDemoSnapshot().sessions[0];
if (!sample) throw new Error('Expected one sample session');
const latest = {userTurnId: 'u1', assistantTurnId: 'a1', state: 'failed'};
const active = {userTurnId: 'u2', assistantTurnId: 'a2', state: 'running'};
const retained = {
  a1: {userTurnId: 'u1', assistantTurnId: 'a1', state: 'completed'},
  a3: {userTurnId: 'u3', assistantTurnId: 'a3', state: 'completed'},
  wrong: {userTurnId: 'u4', assistantTurnId: 'a4', state: 'completed'}
};
const session: Session = {...sample, latestTurn: latest, activeTurns: [active]};

it.each([
  ['the latest user turn', 'u1', latest],
  ['the latest assistant turn before a retained copy', 'a1', latest],
  ['an active turn', 'a2', active],
  ['a retained turn', 'a3', retained.a3],
  ['nothing for a retained row that names another turn', 'wrong', undefined],
  ['nothing for an unknown ID', 'u9', undefined],
  ['nothing for an inherited property name', 'constructor', undefined],
  ['nothing for an empty ID', '', undefined],
  ['nothing for a null ID', null, undefined],
  ['nothing for a missing ID', undefined, undefined]
])('matches %s', (_case, turnId, turn) => {
  expect(matchingTurn({session, retained, undecoratedIds: new Set()}, turnId)).toBe(turn);
});

it.each(['u1', 'a2', 'a3'])('leaves the undecorated ID %s without a turn', (turnId) => {
  expect(matchingTurn({session, retained, undecoratedIds: new Set([turnId])}, turnId)).toBeUndefined();
});

it('matches nothing when a session has no turns', () => {
  const quiet = {...session, latestTurn: null, activeTurns: []};
  expect(matchingTurn({session: quiet, retained: {}, undecoratedIds: new Set()}, 'u1')).toBeUndefined();
});

it.each([
  ['unbound:', [], 'No source is registered'],
  ['source:peer', ['agent' as const], 'does not offer message history'],
  ['source:peer', ['history' as const], undefined]
])('explains %s with the actions %j', (providerInstance, supportedActions, notice) => {
  const text = historyNotice({...session, providerInstance, supportedActions});
  if (notice) expect(text).toContain(notice);
  else expect(text).toBeUndefined();
});
