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
