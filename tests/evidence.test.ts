/** @file Durable evidence remains visible through metadata-only refreshes. */
import {expect, it} from 'bun:test';
import {Schema} from 'effect';
import {SessionSchema} from '../src/contracts';
import {createDemoSnapshot} from '../src/demo';
import {evidenceLabel} from '../src/ui/board-model';

it('distinguishes carried durable evidence from a never-observed metadata session', () => {
  const sample = createDemoSnapshot().sessions[0];
  if (!sample) throw new Error('Demo corpus needs a session');
  const carried = {...sample, source: 'metadata', freshness: 'unavailable', lastEvidenceGeneration: 3} as const;
  expect(evidenceLabel(carried, 4)).toContain('Carried forward from generation 3');
  expect(evidenceLabel({...carried, lastEvidenceGeneration: null}, 4)).toBe('Metadata only');
});

it('labels journalled collector enrichment separately from a lazy sidecar read', () => {
  const sample = createDemoSnapshot().sessions[0];
  if (!sample) throw new Error('Demo corpus needs a session');
  const enriched = Schema.decodeUnknownSync(SessionSchema)({
    ...sample,
    source: 'persisted',
    freshness: 'synced',
    activitySource: 'collector'
  });
  expect(evidenceLabel(enriched, 4)).toBe('Collector enrichment; journalled');
});

it.each([3, 8])('does not compare secondary evidence with primary generation %i', (primary) => {
  const sample = createDemoSnapshot().sessions[0];
  if (!sample) throw new Error('Demo corpus needs a session');
  const secondary = Schema.decodeUnknownSync(SessionSchema)({
    ...sample,
    source: 'persisted',
    freshness: 'synced',
    providerInstance: 'source:peer',
    lastEvidenceGeneration: 3
  });
  expect(evidenceLabel(secondary, primary)).toBe('Durable evidence from generation 3; current generation unavailable');
  const collector = {...createDemoSnapshot().collector, generation: primary};
  expect(evidenceLabel(secondary, collector)).toContain('current generation unavailable');
  const peer = {...collector, providerInstance: 'source:peer', generation: 3};
  expect(evidenceLabel(secondary, {...collector, sources: [peer]})).toBe('Durable evidence in generation 3; synced');
  expect(evidenceLabel(secondary, {...collector, sources: [{...peer, generation: 4}]})).toBe(
    'Carried forward from generation 3'
  );
  const legacy = {...secondary, providerInstance: undefined};
  expect(evidenceLabel(legacy, primary)).toBe(
    primary === 3 ? 'Durable evidence in generation 3; synced' : 'Carried forward from generation 3'
  );
});

it('requires a consistent primary flag before comparing a scalar generation', () => {
  const sample = createDemoSnapshot().sessions[0];
  if (!sample) throw new Error('Demo corpus needs a session');
  const decode = Schema.decodeUnknownSync(SessionSchema);
  const facts = {...sample, source: 'persisted', freshness: 'synced', lastEvidenceGeneration: 5};
  const primary = decode({...facts, isPrimarySource: true});
  expect(primary.isPrimarySource).toBeTrue();
  expect(evidenceLabel(primary, 5)).toBe('Durable evidence in generation 5; synced');
  const unnamedPeer = decode({...facts, isPrimarySource: false});
  expect(evidenceLabel(unnamedPeer, 5)).toContain('current generation unavailable');
  const conflicting = decode({...facts, isPrimarySource: true, providerInstance: 'source:peer'});
  expect(evidenceLabel(conflicting, 5)).toContain('current generation unavailable');
  expect(() => decode({...facts, isPrimarySource: 'false'})).toThrow();
});
