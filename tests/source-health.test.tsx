/** @file Exercise missing source phases and their visible health indicators. */
import {expect, it} from 'bun:test';
import {renderHook} from '@testing-library/react';
import {renderToStaticMarkup} from 'react-dom/server';
import {Schema} from 'effect';
import {type Snapshot, SnapshotSchema} from '../src/contracts';
import {generationFor, sourceFor} from '../src/source-health';
import {evidenceLabel} from '../src/ui/board-model';
import {useSessionUpdates} from '../src/ui/session-updates';
import {SourceHealth} from '../src/ui/source-health';
import {createBoardSnapshot, firstSession, followingSnapshot, updateFirstSession} from './board-fixtures';

const peer = {providerInstance: 'peer', state: 'following', generation: 9, lastReceivedAt: null, lastError: null};

it('clears a peer cue on loss of its phase and resumes with a quiet baseline', () => {
  const session = {...firstSession(createBoardSnapshot()), providerInstance: 'peer', source: 'persisted' as const};
  const board = followingSnapshot([session]);
  const collector = {...board.collector, generation: peer.generation, sources: [peer]};
  const initial: Snapshot = {...board, collector};
  const {result, rerender, unmount} = renderHook((snapshot: Snapshot) => useSessionUpdates(snapshot), {
    initialProps: initial
  });
  const revision = session.lastEventId + 1;
  const changed = updateFirstSession(initial, {title: 'Active peer', lastEventId: revision});
  rerender(changed);
  expect(result.current.get(session.sessionId)).toBe(revision);

  const missing = {...collector, sources: [{...peer, providerInstance: 'other'}]};
  expect(sourceFor(missing, session)).toBeUndefined();
  expect(generationFor(missing, session)).toBeUndefined();
  expect(generationFor(missing.generation, session)).toBeUndefined();
  rerender({...changed, collector: missing});
  expect(result.current.has(session.sessionId)).toBeFalse();
  rerender(updateFirstSession(changed, {title: 'Recovered peer', lastEventId: revision + 1}));
  expect(result.current.has(session.sessionId)).toBeFalse();
  unmount();
});

it('distinguishes blank transport and absent events from provider and primary errors', () => {
  const board = createBoardSnapshot();
  const collector = {
    ...board.collector,
    lastReceivedAt: null,
    lastError: 'Primary unavailable',
    sources: [{...peer, state: 'disconnected', lastError: 'Peer unavailable'}]
  };
  const markup = renderToStaticMarkup(<SourceHealth snapshot={{...board, collector}} connection="  " />);
  expect(markup).toContain('<b>Connection</b> unknown');
  expect(markup).toContain('<b>Last received</b> No event received');
  expect(markup).toContain('<b>peer</b> disconnected · generation 9 · Peer unavailable');
  expect(markup).toContain('<b>Latest source error</b> Primary unavailable');
});

it('keeps primary evidence and update cues when a newer server starts naming its collector', () => {
  const original = {...firstSession(createBoardSnapshot()), source: 'persisted' as const};
  const baseline = followingSnapshot([original]);
  const revision = original.lastEventId + 1;
  const projection = {
    ...original,
    providerInstance: 'lody-default',
    isPrimarySource: true,
    title: 'New server observation',
    lastEventId: revision,
    lastEvidenceGeneration: baseline.collector.generation,
    freshness: 'synced'
  };
  const next = Schema.decodeUnknownSync(SnapshotSchema)({
    ...baseline,
    collector: {...baseline.collector, providerInstance: projection.providerInstance},
    sessions: [projection]
  });
  const session = firstSession(next);
  const {result, rerender, unmount} = renderHook((snapshot: Snapshot) => useSessionUpdates(snapshot), {
    initialProps: baseline
  });
  rerender(next);
  expect(result.current.get(session.sessionId)).toBe(revision);
  unmount();
  expect(sourceFor(baseline.collector, session)).toBe(baseline.collector);
  expect(sourceFor(next.collector, session)).toBe(next.collector);
  expect(sourceFor(next.collector, {...session, providerInstance: 'different'})).toBeUndefined();
  expect(evidenceLabel(session, next.collector)).toContain('Durable evidence in generation');
  expect(generationFor(next.collector.generation, session)).toBe(next.collector.generation);
});

it('rejects ambiguous primary claims without borrowing a peer generation', () => {
  const board = createBoardSnapshot();
  const sample = firstSession(board);
  const named = {...sample, providerInstance: 'custom', isPrimarySource: true};
  expect(generationFor(9, named)).toBe(9);
  expect(generationFor(9, {...named, isPrimarySource: undefined})).toBeUndefined();
  expect(generationFor(9, {...named, isPrimarySource: false})).toBeUndefined();
  const collector = {...board.collector, sources: [peer]};
  expect(sourceFor(collector, {...named, providerInstance: peer.providerInstance})).toBeUndefined();
  for (const providerInstance of ['source:peer', 'unbound:', '']) {
    const contradictory = {...named, providerInstance};
    expect(generationFor(9, contradictory)).toBeUndefined();
    expect(sourceFor(collector, contradictory)).toBeUndefined();
  }
});

it('keeps unbound evidence separate even when the primary generation matches', () => {
  const board = createBoardSnapshot();
  const unbound = {
    ...firstSession(board),
    source: 'persisted' as const,
    providerInstance: 'unbound:',
    isPrimarySource: false,
    navigation: null,
    supportedActions: [],
    activitySource: undefined,
    lastEvidenceGeneration: peer.generation
  };
  const collector = {...board.collector, generation: peer.generation, sources: [peer]};
  const decoded = Schema.decodeUnknownSync(SnapshotSchema)({...board, collector, sessions: [unbound]});
  const session = firstSession(decoded);
  expect(sourceFor(decoded.collector, session)).toBeUndefined();
  expect(generationFor(decoded.collector, session)).toBeUndefined();
  expect(evidenceLabel(session, decoded.collector)).toContain('current generation unavailable');
});
