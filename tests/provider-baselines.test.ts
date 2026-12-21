/** @file Check source identity and independent peer baselines across generated reconnects. */
import {expect, it} from 'bun:test';
import {renderHook} from '@testing-library/react';
import fc from 'fast-check';
import type {Snapshot} from '../src/contracts';
import {generationFor, sourceFor} from '../src/source-health';
import {useSessionUpdates} from '../src/ui/session-updates';
import {createBoardSnapshot, firstSession, followingSnapshot} from './board-fixtures';

const peer = {providerInstance: 'local:one', state: 'following', generation: 9, lastReceivedAt: null, lastError: null};
const primaryName = fc.constantFrom(undefined, 'lody-default', 'cloud');
const instance = fc.oneof(primaryName, fc.constantFrom('', ' ', peer.providerInstance), fc.string({maxLength: 12}));

/** Unknown or contradictory names must never fall back to the primary. */
function excludesPrimary(owner: string | undefined, claim: boolean | undefined): boolean {
  if (claim === false) return true;
  if (owner === undefined) return false;
  return owner.includes(':') || owner.trim() === '';
}

/** Verify that legacy sessions and unbound aliases keep independent scope. */
function verifyIdentity(primary: string | undefined, owner: string | undefined, claim: boolean | undefined): void {
  const base = firstSession(createBoardSnapshot());
  const board = followingSnapshot([base]);
  const collector = {...board.collector, providerInstance: primary, generation: 3, sources: [peer]};
  const session = {...base, providerInstance: owner, isPrimarySource: claim};
  const selected = sourceFor(collector, session);
  expect(generationFor(collector, session)).toBe(selected?.generation);

  if (excludesPrimary(owner, claim)) {
    expect(selected).not.toBe(collector);
    expect(generationFor(3, session)).toBeUndefined();
  }
  if (owner === peer.providerInstance) expect(selected).toBe(claim ? undefined : peer);
  if (owner === undefined && claim !== false) expect(selected).toBe(collector);
  if (owner !== peer.providerInstance) expect(selected).not.toBe(peer);
}

it('never borrows a generation from an unrelated source', () => {
  fc.assert(fc.property(primaryName, instance, fc.constantFrom(undefined, true, false), verifyIdentity));
});

/** Reconnection starts a new generation in the following phase. */
function peerFrame(operation: string, generation: number) {
  if (operation === 'missing') return [];
  const state = operation === 'generation' ? 'following' : operation;
  return [{...peer, state, generation}];
}

const changes = fc.constantFrom('connecting', 'following', 'generation', 'disabled', 'missing', 'catalogue_ready');

/** Every restart or loss of ownership clears only the affected session's cue. */
function verifyPeerChanges(history: readonly string[]): void {
  const base = {...firstSession(createBoardSnapshot()), source: 'persisted' as const};
  const primary = {...base, sessionId: 'primary', providerInstance: 'cloud', isPrimarySource: true};
  const secondary = {...base, sessionId: 'secondary', providerInstance: peer.providerInstance, isPrimarySource: false};
  const board = followingSnapshot([primary, secondary]);
  const collector = {...board.collector, providerInstance: 'cloud', sources: [peer]};
  const initial: Snapshot = {...board, collector};
  const {result, rerender, unmount} = renderHook(useSessionUpdates, {
    initialProps: initial
  });
  try {
    const revision = base.lastEventId + 1;
    const sessions = initial.sessions.map((session) => ({...session, title: 'Changed', lastEventId: revision}));
    rerender({...initial, sessions});
    expect(result.current.size).toBe(2);
    let generation = peer.generation;
    let retained = true;
    for (const operation of history) {
      if (operation === 'generation') generation++;
      const sources = peerFrame(operation, generation);
      rerender({...initial, sessions, collector: {...collector, sources}});
      retained = retained && ['following', 'disabled'].includes(operation);
      expect(result.current.get(primary.sessionId)).toBe(revision);
      expect(result.current.has(secondary.sessionId)).toBe(retained);
    }
  } finally {
    unmount();
  }
}

it('isolates primary cues from changes to peer health and generation', () => {
  fc.assert(fc.property(fc.array(changes, {minLength: 1, maxLength: 12}), verifyPeerChanges), {numRuns: 50});
});
